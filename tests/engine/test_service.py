import json
from pathlib import Path
import shutil
import subprocess
import pytest
from jsonschema import Draft202012Validator
from apps.coordinator.engine.service import EngineService

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = Draft202012Validator(json.loads((ROOT/'packages/protocol/worker-message.schema.json').read_text()))

class Clock:
    now = 0.0
    def __call__(self): return self.now

@pytest.fixture
def setup():
    c = Clock()
    e = EngineService(clock=c, lease_ms=1000)
    for wid in ('host','phone'):
        e.on_worker_join(wid,['mandelbrot.v1'],1)
    return e,c

def job(e,w=65,h=65,m=32):
    return e.create_job(dict(kernel='mandelbrot.v1',image_width=w,image_height=h,max_iterations=m))

def ready(e,c,wid='host'):
    msg=e.on_worker_ready(wid,1,c.now)
    SCHEMA.validate(msg)
    return msg['payload'] if msg['type']=='task.assign' else None

def result(a,values=None,ms=10):
    p=a['input']
    return {k:a[k] for k in ('job_id','task_id','attempt_id')} | dict(iterations=values if values is not None else [1]*(p['width']*p['height']),compute_ms=ms)

def submit(e,c,a,wid='host',values=None):
    msg=e.on_worker_result(wid,result(a,values),c.now)
    SCHEMA.validate(msg)
    return msg['payload']['status']

def failure(a,code='compute_error'):
    return {k:a[k] for k in ('job_id','task_id','attempt_id')} | {'code':code}

def test_job_validation_and_one_active(setup):
    e,c=setup
    for w in (0,2049,True,1.0):
        with pytest.raises(ValueError): job(e,w=w)
    j=job(e)
    assert j['status']=='queued' and j['total_tasks']==4
    with pytest.raises(ValueError): job(e)
    with pytest.raises(KeyError): e.get_job('missing')
    assert e.cancel_job(j['job_id'])['status']=='cancelled'
    assert job(e)['status']=='queued'

def test_clipped_tiles_and_out_of_order_aggregation(setup):
    e,c=setup
    j=job(e); jid=j['job_id']
    a=ready(e,c); b=ready(e,c,'phone')
    assert a['input']['width']==64 and b['input']['width']==1
    c.now=.1
    assert submit(e,c,b,'phone',[2]*64)=='committed'
    assert submit(e,c,a)=='committed'
    a=ready(e,c); b=ready(e,c,'phone')
    assert a['input']['height']==1 and b['input']['width']==b['input']['height']==1
    c.now=.2
    assert submit(e,c,b,'phone',[4])=='committed'
    assert submit(e,c,a,'host',[3]*64)=='committed'
    assert e.get_image(jid)==([1]*64+[2])*64+[3]*64+[4]
    assert e.get_job(jid)['status']=='completed'
    assert e.get_job(jid)['committed_tasks']==4
    assert e.list_workers()[0]['completed_tasks']==2
    c.now=4
    assert e.get_job(jid)['elapsed_ms']==200

def test_expired_attempt_reassigned_and_duplicate(setup):
    e,c=setup; j=job(e,2,2)
    a=ready(e,c); c.now=1
    b=ready(e,c,'phone')
    assert a['task_id']==b['task_id'] and a['attempt_id']!=b['attempt_id']
    assert submit(e,c,a)=='stale'
    c.now=1.1
    assert submit(e,c,b,'phone')=='committed'
    assert submit(e,c,b,'phone')=='stale'
    assert e.get_job(j['job_id'])['committed_tasks']==1

def test_wrong_worker_bad_values_and_duplicate_ready(setup):
    e,c=setup; j=job(e,2,2,m=5); a=ready(e,c)
    with pytest.raises(ValueError): ready(e,c)
    assert submit(e,c,a,'phone')=='stale'
    for values in ([1], [1,1,1,6],[1,1,1,True],[1,1,1,1.0]):
        assert submit(e,c,a,values=values)=='rejected'
    assert e.on_worker_result('host',result(a,ms=float('nan')),c.now)['payload']['status']=='rejected'
    assert e.get_job(j['job_id'])['committed_tasks']==0
    assert submit(e,c,a)=='committed'

def test_disconnect_requeues_immediately(setup):
    e,c=setup; job(e,2,2); a=ready(e,c)
    e.on_worker_leave('host',c.now)
    b=ready(e,c,'phone')
    assert b['task_id']==a['task_id']
    assert submit(e,c,a)=='stale'
    assert submit(e,c,b,'phone')=='committed'
    with pytest.raises(ValueError): ready(e,c)

def test_retry_budget_and_new_job(setup):
    e,c=setup; j=job(e,2,2)
    for _ in range(3):
        a=ready(e,c)
        msg=e.on_worker_failed('host',failure(a),c.now)
        SCHEMA.validate(msg)
        assert msg['payload']['status']=='rejected'
    assert e.get_job(j['job_id'])['status']=='failed'
    assert ready(e,c) is None
    assert job(e)['status']=='queued'

def test_cancel_prevents_late_commit(setup):
    e,c=setup; j=job(e,2,2); a=ready(e,c)
    assert e.cancel_job(j['job_id'])['status']=='cancelled'
    assert submit(e,c,a)=='stale'
    assert e.get_job(j['job_id'])['committed_tasks']==0
    with pytest.raises(ValueError): e.get_image(j['job_id'])

def test_unsupported_worker_and_slot_limit(setup):
    e,c=setup; job(e,2,2)
    e.on_worker_join('other',['unknown'],4)
    assert ready(e,c,'other') is None
    with pytest.raises(ValueError): e.on_worker_ready('host',2,0)
    a=ready(e,c)
    e.on_worker_failed('host',failure(a,'unsupported'),c.now)
    assert ready(e,c) is None
    assert ready(e,c,'phone')['task_id']==a['task_id']

def test_real_kernel_matches_host_only_and_distributed(setup):
    node=shutil.which('node')
    if not node: pytest.skip('Node required for cross-language kernel verification')
    kernel=(ROOT/'packages/compute-kernels/mandelbrot.mjs').as_uri()
    def compute(tiles):
        script=f'import {{mandelbrotTile}} from {json.dumps(kernel)}; const tiles=JSON.parse(process.argv[1]); console.log(JSON.stringify(tiles.map(t=>Array.from(mandelbrotTile(t)))));'
        return json.loads(subprocess.check_output([node,'--input-type=module','-e',script,json.dumps(tiles)],text=True))
    e,c=setup; j=job(e,67,9)
    a=ready(e,c); b=ready(e,c,'phone')
    values=compute([a['input'],b['input']])
    c.now=.1; assert submit(e,c,b,'phone',values[1])=='committed'
    c.now=.2; assert submit(e,c,a,'host',values[0])=='committed'
    first=e.get_image(j['job_id'])
    j2=job(e,67,9)
    for _ in range(2):
        a=ready(e,c); v=compute([a['input']])[0]; c.now+=.1
        assert submit(e,c,a,'host',v)=='committed'
    assert first==e.get_image(j2['job_id'])
    # Independent reference of the same mathematical formula, across every pixel.
    reference=[]
    for y in range(9):
        for x in range(67):
            cx=-2.5+3.5*(x+.5)/67; cy=-1.5+3*(y+.5)/9
            a=b=0.; n=0
            while a*a+b*b<=4 and n<32:
                a,b=a*a-b*b+cx,2*a*b+cy; n+=1
            reference.append(n)
    assert first==reference

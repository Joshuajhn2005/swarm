import pytest
from scripts.check_scope import allowed, author_lane, load_policy, violations

def test_network_scope_and_rename():
    p = load_policy()['lanes']['network']
    assert allowed('apps/coordinator/networking/session.py', p)
    assert allowed('apps/coordinator/main.py', p)
    assert not allowed('apps/coordinator/networking-other/a.py', p)
    assert violations(['apps/coordinator/engine/leases.py','apps/coordinator/networking/a.py'], p) == ['apps/coordinator/engine/leases.py']

def test_ui_and_runtime_do_not_overlap():
    p = load_policy()['lanes']
    assert allowed('apps/worker-web/src/App.tsx', p['ui'])
    assert not allowed('packages/worker-runtime/worker.mjs', p['ui'])
    assert allowed('packages/worker-runtime/worker.mjs', p['runtime'])
    assert not allowed('packages/protocol/worker-message.schema.json', p['runtime'])

def test_author_mapping():
    p = load_policy()
    p['lanes']['network']['github'] = 'ExampleNetwork'
    assert author_lane(p['lead'].upper(), p) == 'lead'
    assert author_lane('examplenetwork', p) == 'network'
    with pytest.raises(ValueError):
        author_lane('unknown-not-registered', p)

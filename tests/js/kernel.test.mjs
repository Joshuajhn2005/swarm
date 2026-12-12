import test from 'node:test';
import assert from 'node:assert/strict';
import {mandelbrotTile} from '../../packages/compute-kernels/mandelbrot.mjs';
const input={image_width:8,image_height:8,x:0,y:0,width:8,height:8,max_iterations:32};
test('deterministic and split tiles reproduce whole image',()=>{
 const whole=mandelbrotTile(input);assert.equal(whole.length,64);assert.deepEqual(whole,mandelbrotTile(input));
 const a=mandelbrotTile({...input,height:4}),b=mandelbrotTile({...input,y:4,height:4});assert.deepEqual([...a,...b],[...whole]);assert.ok(whole.some(n=>n===32));
});
test('reject invalid geometry and excessive limits',()=>{assert.throws(()=>mandelbrotTile({...input,x:7}));assert.throws(()=>mandelbrotTile({...input,max_iterations:4097}));});

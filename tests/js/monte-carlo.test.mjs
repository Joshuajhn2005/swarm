import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import test from 'node:test';
import {monteCarloTile} from '../../packages/compute-kernels/monte-carlo.mjs';

const input = {image_width: 64, image_height: 64, x: 0, y: 0,
    width: 64, height: 64, max_iterations: 64};

test('Monte Carlo matches the independent reference and is invariant under tiling', () => {
    const result = monteCarloTile(input);
    const bytes = Buffer.alloc(result.length * 2);
    result.forEach((value, index) => bytes.writeUInt16LE(value, index * 2));
    assert.equal(createHash('sha256').update(bytes).digest('hex'),
        '25e54141dc89906c82c1c004b8bbebd31029836104410001b657d6f284be809b');
    const top = monteCarloTile({...input, height: 32});
    const bottom = monteCarloTile({...input, y: 32, height: 32});
    assert.deepEqual([...result], [...top, ...bottom]);
});

test('Monte Carlo rejects unsupported bounds', () => {
    assert.throws(() => monteCarloTile({...input, max_iterations: 4097}), RangeError);
    assert.throws(() => monteCarloTile({...input, x: 1}), RangeError);
});

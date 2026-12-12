import {mandelbrotTile} from '../kernels/mandelbrot.mjs';
self.onmessage = ({data}) => {
  try {
    const start=performance.now(), iterations=mandelbrotTile(data);
    self.postMessage({iterations,compute_ms:performance.now()-start},[iterations.buffer]);
  } catch(e) { self.postMessage({error:String(e)}); }
};

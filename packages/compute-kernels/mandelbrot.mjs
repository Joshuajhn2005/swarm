// Deterministic CPU tile kernel, version 1. Integer iteration counts.
export function mandelbrotTile(p) {
  const {image_width: W,image_height: H,x,y,width:w,height:h,max_iterations:m}=p;
  if (![W,H,x,y,w,h,m].every(Number.isSafeInteger) || W<1 || H<1 || W>8192 || H>8192 || x<0 || y<0 || w<1 || h<1 || w>64 || h>64 || x+w>W || y+h>H || m<1 || m>4096) throw new RangeError('invalid tile');
  const out = new Uint16Array(w*h);
  for(let j=0;j<h;j++) for(let i=0;i<w;i++) {
    const cx=-2.5+3.5*(x+i+0.5)/W, cy=-1.5+3*(y+j+0.5)/H;
    let a=0,b=0,n=0;
    while(a*a+b*b<=4 && n<m){const next=a*a-b*b+cx;b=2*a*b+cy;a=next;n++;}
    out[j*w+i]=n;
  }
  return out;
}

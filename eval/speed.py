import sys, time, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from embedders import get_embedder, load_image
import glob
ims=[load_image(p) for p in sorted(glob.glob(os.path.join(os.path.dirname(__file__), 'data', 'cats', '*', '*')))[:8]]
for k in sys.argv[1:]:
    e=get_embedder(k); e.embed(ims[:1])
    t=time.time(); v=e.embed(ims); dt=(time.time()-t)/len(ims)
    print(f'{k}: {dt:.2f} s/photo (with flip), dim={v.shape[1]}', flush=True)

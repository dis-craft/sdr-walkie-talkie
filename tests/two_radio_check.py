import sys,tempfile,shutil; sys.path.insert(0,sys.argv[1]+"/tests")
import fake_uhd as f
prof=sys.argv[2]; off=float(sys.argv[3]) if len(sys.argv)>3 else 300.
# A talks, B answers after 1 s, A answers fast (0.35 s), B fast, then 6 s silence and A again
P={"A":[[2,4],[7.35,9.35],[18,20]],"B":[[5,7],[9.7,11.7]]}; C=[1.9,4.95,7.3,9.65,17.9,21.5]
d=tempfile.mkdtemp(dir="/dev/shm")
try:
    r=f.converse(d,prof,P,C,off)
    for i,w in enumerate("ABABA"):
        y="B" if w=="A" else "A"; g=lambda n,k:r[n]["checks"][i+1][k]-r[n]["checks"][i][k]
        print(f"{prof:8s} {w}->{y}: sent {g(w,'tx'):3d} | {y} decoded {g(y,'rx'):3d} played {g(y,'played')+g(y,'fec'):3d} concealed {g(y,'plc'):3d} late {g(y,'late'):2d} | {w} played {g(w,'played')} of its OWN frames")
    for n in "AB": x=r[n]; print(f"   radio {n}: bursts {x['bursts']} closed {x['closed']} underflows {x['underflows']} least lead {x['lead_ms']:.0f} ms, stray samples {x['orphans']}, overflows {x['overflows']}")
    if len(sys.argv)>4: [shutil.copy(f"{d}/{n}.log",sys.argv[4]+n+".log") for n in "AB"]
finally: shutil.rmtree(d)

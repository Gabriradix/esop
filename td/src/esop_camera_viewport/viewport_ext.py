from td import *
TOKENS={}

class ESOPViewport:
    def __init__(self,ownerComp):
        self.owner=ownerComp;self.last=None
        # Millisecond timer, not frame callbacks: a paused root timeline stalls frame-based callbacks.
        self.token=str(id(self))
        TOKENS[ownerComp.id]=self.token
        self._schedule()
    def _schedule(self):
        run("o = args[0] if args[0].valid else None\next = getattr(o.ext, 'ESOPViewport', None) if o is not None else None\nif ext is not None and ext.token == args[1]: ext._tick()",
            self.owner,self.token,delayMilliSeconds=250)
    def _tick(self):
        if TOKENS.get(self.owner.id)!=self.token: return
        try:
            if self.owner.allowCooking: self.Update()
        finally:
            self._schedule()
    def Click(self,name):
        p=self.owner.par
        if name in ('sfm','train','final'): p.Mode=name
        elif name=='points': p.Showpoints=not p.Showpoints.eval()
        elif name=='cameras': p.Showcameras=not p.Showcameras.eval()
        elif name=='frame': self.Frame()
    def Begin(self):
        p=self.owner.op('display').panel;self.last=(p.u.val,p.v.val)
    def Drag(self):
        p=self.owner.op('display').panel;now=(p.u.val,p.v.val)
        if self.last:
            self.owner.par.Yaw += (now[0]-self.last[0])*180
            self.owner.par.Pitch=max(-89,min(89,self.owner.par.Pitch.eval()-(now[1]-self.last[1])*180))
        self.last=now
    def Zoom(self,value): self.owner.par.Distance=max(.01,self.owner.par.Distance.eval()*(.9 if value>0 else 1.1))
    def Frame(self):
        a=self.owner.par.Alignop.eval()
        if not a: return
        pop=a.op('out_cameras');n=pop.numPoints()
        if not n: return
        points=pop.points('P',startIndex=0,count=n)
        lo=[min(p[k] for p in points) for k in range(3)];hi=[max(p[k] for p in points) for k in range(3)]
        for k,axis in enumerate('xyz'): self.owner.par['Target'+axis]=(lo[k]+hi[k])*.5
        self.owner.par.Distance=max(.1,max(hi[k]-lo[k] for k in range(3))*1.5)

    def Update(self):
        data=self.owner.op('splat_source')
        ready=data.numPoints()>0
        active=self.owner.par.Mode.eval()!='sfm' and ready
        render=self.owner.op('splat_render')
        if render.allowCooking!=active: render.allowCooking=active
        self.owner.op('view_switch').par.index=1 if active else 0

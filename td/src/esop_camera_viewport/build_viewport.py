"""Build the portable ESOP Camera Viewport inside TouchDesigner."""
from td import *

def build(v):
    v.par.parentshortcut = 'esopview'
    v.par.align = 'verttb'
    v.par.w, v.par.h = 1000, 700
    v.viewer = True
    p = v.appendCustomPage('Viewport') if v.par['Mode'] is None else None
    if p is not None:
        m = p.appendMenu('Mode')[0]; m.menuNames=['sfm','train','final']; m.menuLabels=['Alignment / SfM','Live training','Finished splat']; m.val='sfm'
        for name,label in [('Alignop','Alignment operator'),('Trainop','Training operator'),('Splatinop','Finished splat operator')]: p.appendCOMP(name,label=label)
        for name,val in [('Showpoints',True),('Showcameras',True)]: p.appendToggle(name)[0].val=val
        for name,val in [('Yaw',30),('Pitch',15),('Distance',6),('Pointsize',3),('Camerasize',0.02)]: p.appendFloat(name)[0].val=val
        p.appendXYZ('Target')
        p.appendPulse('Frame',label='Frame SfM scene')
    def make(kind,name,parent=v): return parent.op(name) or parent.create(kind,name)
    cam=make(cameraCOMP,'camera')
    for axis,expr in [('x','math.sin(math.radians(parent.esopview.par.Yaw))*math.cos(math.radians(parent.esopview.par.Pitch))'),('y','math.sin(math.radians(parent.esopview.par.Pitch))'),('z','math.cos(math.radians(parent.esopview.par.Yaw))*math.cos(math.radians(parent.esopview.par.Pitch))')]:
        cam.par['t'+axis].expr='parent.esopview.par.Target'+axis+' + parent.esopview.par.Distance*'+expr
    target=make(nullCOMP,'target')
    for axis in 'xyz': target.par['t'+axis].expr='parent.esopview.par.Target'+axis
    cam.par.lookat='target'
    for name,target_name,color in [('sfm_points','out_points',(1,1,1)),('sfm_cameras','out_cameras',(1,.55,.12))]:
        geo=make(geometryCOMP,name)
        for child in geo.children:
            if child.isSOP or child.isPOP: child.render=False;child.display=False
        data=make(selectPOP,'data',geo)
        data.par.pop.expr="parent.esopview.par.Alignop.eval().op('"+target_name+"') if parent.esopview.par.Alignop.eval() else None"
        marker=make(boxSOP,'marker',geo)
        for axis in 'xyz': marker.par['size'+axis].expr='parent.esopview.par.Camerasize' if name=='sfm_cameras' else 'parent.esopview.par.Pointsize * 0.001'
        marker.render=True;marker.display=True
        geo.par.instancing=True;geo.par.instanceop='./data'
        for axis,i in zip('xyz',range(3)): geo.par['instancet'+axis].expr="'P("+str(i)+")' if me.op('data').numPoints() else ''"
        mat=make(constantMAT,'point_color' if name=='sfm_points' else 'camera_material')
        for axis,value in zip('rgb',color): mat.par['color'+axis]=value
        if name=='sfm_points':
            geo.par.instancecolorop='./data'
            for axis,i in zip('rgb',range(3)): geo.par['instance'+axis].expr="'Color("+str(i)+")' if me.op('data').numPoints() else ''"
        geo.par.material=mat
        geo.par.render.expr='parent.esopview.par.Showpoints' if name=='sfm_points' else 'parent.esopview.par.Showcameras'
    sfm=make(renderTOP,'sfm_render');sfm.par.camera=cam;sfm.par.geometry='sfm_points sfm_cameras'
    sfm.par.bgcolora=1;sfm.par.resolutionw=1280;sfm.par.resolutionh=720
    templates=v.op('templates')
    splat=v.op('splat_render') or v.copy(templates.op('esop_splat_render'),name='splat_render')
    splat.allowCooking=False;splat.par.Camera='camera'
    source=make(selectPOP,'splat_source')
    source.par.pop.expr="(parent.esopview.par.Trainop.eval().op('out1') if parent.esopview.par.Mode == 'train' and parent.esopview.par.Trainop.eval() and parent.esopview.par.Trainop.eval().op('out1').numPoints() > 0 else parent.esopview.par.Splatinop.eval().op('out1') if parent.esopview.par.Splatinop.eval() else None)"
    splat.inputConnectors[0].connect(source)
    switch=make(switchTOP,'view_switch');switch.inputConnectors[0].connect(sfm);switch.inputConnectors[1].connect(splat.outputConnectors[0])
    switch.par.index.expr="0 if parent.esopview.par.Mode == 'sfm' else 1"
    out=make(outTOP,'out1');out.inputConnectors[0].connect(switch)
    bar=make(containerCOMP,'toolbar');bar.par.align='horizlr';bar.par.hmode='fill';bar.par.vmode='fixed';bar.par.h=34;bar.par.spacing=4
    for order,(name,label) in enumerate([('sfm','Alignment'),('train','Training'),('final','Finished'),('points','Points'),('cameras','Cameras'),('frame','Frame')]):
        b=make(containerCOMP,name,bar);b.par.alignorder=order;b.par.hmode='fill';b.par.vmode='fill';b.par.bgalpha=1;b.par.bgcolorr=.18;b.par.bgcolorg=.2;b.par.bgcolorb=.23
        t=make(textCOMP,'label',b);t.par.text=label;t.par.hmode='fill';t.par.vmode='fill';t.par.clickthrough=True;t.par.scaletofit='onlyshrink';t.par.fontsize=13
        e=make(panelexecuteDAT,'click',b);e.par.panelvalue='lselect';e.par.offtoon=True
        e.text="def onOffToOn(panelValue):\n    parent.esopview.ext.ESOPViewport.Click('"+name+"')\n"
    display=make(containerCOMP,'display');display.par.hmode='fill';display.par.vmode='fill';display.par.alignorder=1;display.par.top=out;display.par.topfill='best';display.par.mousewheel=True
    status=make(textCOMP,'status');status.par.hmode='fill';status.par.vmode='fixed';status.par.h=26;status.par.alignorder=2;status.par.fontsize=12;status.par.scaletofit='onlyshrink'
    status.par.text.expr="'Mode: '+parent.esopview.par.Mode.eval()+' | Drag: orbit | Wheel: zoom | SfM preview appears when alignment data is available'"
    mouse=make(panelexecuteDAT,'navigation');mouse.par.panels='display';mouse.par.panelvalue='lselect wheel';mouse.par.offtoon=True;mouse.par.whileon=True;mouse.par.valuechange=True
    mouse.text="def onOffToOn(p):\n    parent.esopview.ext.ESOPViewport.Begin()\ndef whileOn(p):\n    if p.name == 'lselect': parent.esopview.ext.ESOPViewport.Drag()\ndef onValueChange(p,prev):\n    if p.name == 'wheel': parent.esopview.ext.ESOPViewport.Zoom(float(p))\n"
    pulse=make(parameterexecuteDAT,'pulses');pulse.par.op='..';pulse.par.pars='Frame';pulse.par.onpulse=True
    pulse.text='def onPulse(par):\n    parent().ext.ESOPViewport.Frame()\n'
    for i,o in enumerate(v.children): o.nodeX=(i%5)*220;o.nodeY=-(i//5)*160;o.viewer=not o.isDAT
    for o in [v]+v.findChildren(type=COMP):
        if o.par['resizecomp'] is not None: o.par.resizecomp=o;o.par.repocomp=o;o.resetNodeSize()
    # Updates run from the extension's millisecond timer (works with a paused timeline);
    # the lifecycle DAT only re-initialises the extension after the .tox is created/loaded.
    life=make(executeDAT,'lifecycle');life.par.framestart=False;life.par.start=True;life.par.create=True
    life.text="def onCreate():\n    if parent().allowCooking: parent().initializeExtensions()\ndef onStart():\n    onCreate()\n"
    return v


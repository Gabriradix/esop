"""Add video inputs, per-process progress and resource status to ESOP Workflow UI.

Run inside TouchDesigner after ``build_ui.build``; safe to run repeatedly:

    upgrade(root, src)    # src = <esop>/td/src/esop_ui: also reloads the text DATs
    upgrade(root)         # layout only, DATs already synced

The owner extension supplies DoSourcephotos, DoBrowsevideo, DoUsemovie and DoInputsettings,
and writes Resourceinfo once a second from the `resource_monitor` text DAT and the `perform`
CHOP. All colours/sizes are root pars.
"""
from td import *


def upgrade(root, src=None):
    root.par.parentshortcut = 'esopui'
    S = 'parent.esopui.par.'
    A = S + 'Alignop.eval()'
    T = S + 'Trainop.eval()'
    HALFGAP = S + 'Gap / 2'

    page = next((p for p in root.customPages if p.name == 'Workflow'), None)
    if page is None:
        page = root.appendCustomPage('Workflow')
    if root.par['Resourceinfo'] is None:
        page.appendStr('Resourceinfo', label='Resource monitor')[0].val = 'Resource monitor starting...'
    for name, label, value in (('Inputstriph', 'Input strip height', 76),
                               ('Processstriph', 'Process strip height', 50),
                               ('Resourceh', 'Resource monitor height', 30),
                               ('Labelh', 'Strip label height', 20),
                               ('Barh', 'Progress bar height', 6),
                               ('Viewcardh', 'View card height', 190)):
        if root.par[name] is None:
            p = page.appendInt(name, label=label)[0]
            p.default = value
            p.val = value

    # An earlier layout used the DAT's name for the status strip.
    old = root.op('resource_monitor')
    if old is not None and old.isCOMP:
        if root.op('resource_strip') is None:
            old.name = 'resource_strip'
        else:
            old.destroy()

    def colors(o, prefix, name):
        for c in 'rgb':
            o.par[prefix + c].expr = S + name + c

    def box(parent, name, order, height=None, align='none', bg='Panel'):
        c = parent.op(name) or parent.create(containerCOMP, name)
        c.par.align = align
        c.par.hmode = 'fill'
        c.par.vmode = 'fill' if height is None else 'fixed'
        if height is not None:
            c.par.h.expr = height
        c.par.alignorder = order
        c.par.offsetx = 0
        c.par.offsety = 0
        c.par.bgalpha = 1 if bg else 0
        if bg:
            colors(c, 'bgcolor', bg)
        c.viewer = True
        c.par.resizecomp = c
        c.par.repocomp = c
        return c

    def text(parent, name, order, value=None, expression=None, height=None):
        t = parent.op(name) or parent.create(textCOMP, name)
        t.par.hmode = 'fill'
        t.par.vmode = 'fill' if height is None else 'fixed'
        if height is not None:
            t.par.h.expr = height
        t.par.alignorder = order
        t.par.offsetx = 0
        t.par.offsety = 0
        t.par.editmode = 'locked'
        t.par.font = 'Open Sans'
        t.par.fontsizeunits = 'panelunits'
        t.par.fontsize.expr = S + 'Fontsmall'
        t.par.scaletofit = 'onlyshrink'
        t.par.alignx = 'left'
        t.par.aligny = 'center'
        t.par.alignymode = 'bbox'
        t.par.clickthrough = True
        t.par.bgalpha = 0
        colors(t, 'fontcolor', 'Ink')
        if expression is not None:
            t.par.text.expr = expression
        else:
            t.par.text = value or ''
        t.viewer = True
        t.par.resizecomp = t
        t.par.repocomp = t
        return t

    def margins(c, sides, expr):
        for m in sides:
            c.par['margin' + m].expr = expr

    # ---------------------------------------------------------------- input strip
    inputs = box(root, 'input_strip', .6, S + 'Inputstriph', 'verttb')
    margins(inputs, 'lr', S + 'Pad')
    margins(inputs, 'tb', HALFGAP)
    inputs.par.spacing.expr = HALFGAP
    buttons = box(inputs, 'buttons', 0, S + 'Buttonh', 'horizlr', None)
    buttons.par.spacing.expr = S + 'Gap'
    for i, (action, label) in enumerate([
        ('sourcephotos', 'Photos'),
        ('browsevideo', 'Video file'),
        ('usemovie', 'Movie TOP'),
        ('inputsettings', 'Input settings'),
    ]):
        b = box(buttons, 'btn_' + action, i, bg='Panelalt')
        b.par.bgalpha.expr = '.75 + me.panel.inside * .25 - me.panel.lselect * .25'
        lab = text(b, 'label', 0, value=label)
        lab.par.alignx = 'center'

    # A wired input wins over the Moviefilein par, as in ESOPAlignExt.VideoSource.
    selection = (
        "('Photos: ' + (a.par.Images.eval() or '(choose a photos folder)')) "
        "if a.par.Inputmode.eval() == 'photos' else "
        "('Video: ' + (a.par.Video.eval() or '(choose a video file)')) "
        "if a.par.Inputmode.eval() == 'video' else "
        "('Movie TOP: ' + (lambda m: m.path if m else '(connect a moviefileinTOP)')"
        "(a.inputs[0] if a.inputs else a.par.Moviefilein.eval()))"
    )
    text(inputs, 'selection', 1, expression=(
        "(lambda a: " + selection + ")(" + A + ") if " + A +
        " else 'Create / connect the workflow to choose an input'"
    ), height=S + 'Labelh')

    # ---------------------------------------------------------------- process strip
    processes = box(root, 'process_strip', .7, S + 'Processstriph', 'horizlr')
    margins(processes, 'lr', S + 'Pad')
    margins(processes, 'tb', HALFGAP)
    processes.par.spacing.expr = S + 'Pad'

    # Videoprogress is 0 for photo runs. Extractedframes > 0 marks a video run, whatever
    # Inputmode says now. The sfm Stage 'extract' is feature extraction, not video frames.
    # Phase turns 'sfm' while Stage / Progress still describe the video, hence the Stage test.
    extraction = (
        "(1.0 if o.par.Extractedframes.eval() > 0 and o.par.Phase.eval() in ('sfm', 'undistort', 'done') "
        "else o.par.Videoprogress.eval())"
    )
    alignment = (
        "(1.0 if o.par.Phase.eval() == 'done' else "
        "0.0 if o.par.Phase.eval() == 'video' or o.par.Stage.eval() == 'video_extract' "
        "else o.par.Progress.eval())"
    )
    training = "(o.par.Step.eval() / max(1, o.par.Total.eval()))"
    # Text after the percentage: what is going on while a bar cannot move yet (launching, ...).
    phase = "o.par.Phase.eval().split(' (')[0]"
    extraction_state = "(str(o.par.Extractedframes.eval()) + ' frames' if o.par.Extractedframes.eval() else '')"
    alignment_state = "('' if " + phase + " in ('idle', 'video') else " + phase + ")"
    training_state = "('' if " + phase + " == 'idle' else " + phase + ")"
    for i, (name, label, target, progress, state) in enumerate([
        ('extraction', 'Frame extraction', A, extraction, extraction_state),
        ('alignment', 'Camera alignment / SfM', A, alignment, alignment_state),
        ('training', 'Splat training', T, training, training_state),
    ]):
        value = '((lambda o: max(0.0, min(1.0, ' + progress + ')))(' + target + ') if ' + target + ' else 0.0)'
        note = "((lambda o: " + state + ")(" + target + ") if " + target + " else '')"
        cell = box(processes, name, i, align='verttb', bg=None)
        cell.par.spacing.expr = HALFGAP
        text(cell, 'label', 0, height=S + 'Labelh', expression=(
            repr(label + ': ') + " + format(100 * " + value + ", '.0f') + '%' + "
            "(lambda s: '  -  ' + s if s else '')(" + note + ")"))
        track = box(cell, 'track', 1, height=S + 'Barh', bg='Panelalt')
        fill = box(track, 'fill', 0, bg='Accent')
        fill.par.hmode = 'anchors'
        fill.par.leftanchor = 0
        fill.par.rightanchor.expr = value
        fill.par.vmode = 'fill'
        fill.par.clickthrough = True

    # ---------------------------------------------------------------- resource strip
    resource = box(root, 'resource_strip', 3, S + 'Resourceh', 'horizlr')
    margins(resource, 'lr', S + 'Pad')
    text(resource, 'status', 0, expression=S + 'Resourceinfo.eval()')

    # The sidebar can scroll at smaller viewport heights; the view card keeps its controls.
    side = root.op('body/sidebar')
    if side is not None:
        side.par.pvscrollbar = 'auto'
        view = side.op('card_view')
        if view is not None:
            view.par.vmode = 'fixed'
            view.par.h.expr = S + 'Viewcardh'
    # Preserve user-sized panels, but give the default layout enough room for the new strips.
    if root.par.h.eval() == 900:
        root.par.h = 1000

    # ---------------------------------------------------------------- logic
    def logic(kind, name, y):
        d = root.op(name) or root.create(kind, name)
        d.nodeX, d.nodeY = -600, y
        d.viewer = True
        return d

    if src is not None:
        for name, y in (('ui_ext', 0), ('resource_monitor', -300)):
            d = logic(textDAT, name, y)
            d.par.language = 'python'
            with open(src + '/' + name + '.py', encoding='utf-8') as f:
                code = f.read()
            if d.text != code:
                d.text = code

    # Real FPS and GPU memory for the resource monitor.
    perform = logic(performCHOP, 'perform', -450)
    for name in ('fps', 'gpumemused'):
        if perform.par[name] is not None:
            perform.par[name] = True

    # Extensions initialise lazily: start the monitor loop on load without waiting for a click.
    life = logic(executeDAT, 'lifecycle', -600)
    life.text = ("# ESOP ui: initialise the extension (starts the resource monitor loop)\n"
                 "def onStart():\n"
                 "\tparent().initializeExtensions()\n"
                 "\n"
                 "def onCreate():\n"
                 "\tparent().initializeExtensions()\n")
    life.par.framestart = False
    life.par.start = True
    life.par.create = True
    life.par.active = True

    pe = root.op('buttons_exec')
    if pe is not None:
        pe.par.panels = ' '.join(root.relativePath(b).lstrip('./') for b in root.findChildren(name='btn_*'))
        pe.par.panelvalue = 'lselect'
        pe.par.offtoon = True

    # ---------------------------------------------------------------- network layout
    stack = [root.op(n) for n in ('header', 'setup', 'input_strip', 'process_strip', 'body',
                                  'footer', 'resource_strip')]
    for i, c in enumerate(k for k in stack if k is not None):
        c.nodeX, c.nodeY = 0, -150 * i
    strips = [inputs, processes, resource]
    for c in strips + [k for s in strips for k in s.findChildren(type=COMP)]:
        panels = [p for p in c.findChildren(depth=1, type=COMP) if p.par['alignorder'] is not None]
        vertical = c.par.align.eval() in ('verttb', 'vertbt')
        for i, p in enumerate(sorted(panels, key=lambda x: x.par.alignorder.eval())):
            p.nodeX, p.nodeY = (0, -150 * i) if vertical else (210 * i, 0)
        c.resetNodeSize()

    root.par.reinitextensions.pulse()
    return root

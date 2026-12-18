"""Builds the ESOP workflow panel (esop_ui). Run inside TouchDesigner:

    exec(open(<esop>/td/src/esop_ui/build_ui.py).read()); build(parentComp, srcDir)

Layout (auto-layout everywhere, sizes from root pars):
  esop_ui (verttb)
  |- header        h=Headerh   title + subtitle
  |- body          fill, horizlr
  |  |- sidebar    w=Sidebarw, verttb: card_align, card_train, card_view
  |  '- viewer     fill, shows Viewtop
  '- footer        h=Footerh   one status line
All colours/sizes are root pars (pages Style, Geom); targets are OP pars (page Targets).
"""


def build(host, src):
	S = 'parent.esopui.par.'

	def rgb(o, group, name):
		for c in 'rgb':
			getattr(o.par, group + c).expr = S + name + c

	def box(p, name, align='none', w=None, h=None, bg='Panel', bgalpha=1.0, order=0):
		c = p.op(name) or p.create(containerCOMP, name)
		c.par.align = align
		c.par.hmode = 'fixed' if w is not None else 'fill'
		c.par.vmode = 'fixed' if h is not None else 'fill'
		if w is not None:
			c.par.w.expr = w if isinstance(w, str) else ''
			if not isinstance(w, str):
				c.par.w = w
		if h is not None:
			c.par.h.expr = h if isinstance(h, str) else ''
			if not isinstance(h, str):
				c.par.h = h
		if bg:
			rgb(c, 'bgcolor', bg)
			c.par.bgalpha = bgalpha
		else:
			c.par.bgalpha = 0
		c.par.offsetx = 0
		c.par.offsety = 0
		c.par.alignorder = order
		c.viewer = True
		return c

	def text(p, name, txt=None, expr=None, size='Fontsize', color='Ink', alpha=1.0, h=None,
			 alignx='left', bold=False, order=0, w=None):
		t = p.op(name) or p.create(textCOMP, name)
		t.par.hmode = 'fixed' if w is not None else 'fill'
		if w is not None:
			t.par.w = w
		t.par.vmode = 'fixed' if h is not None else 'fill'
		if h is not None:
			t.par.h = h
		t.par.editmode = 'locked'
		t.par.font = 'Open Sans'
		t.par.bold = bold
		t.par.fontsizeunits = 'panelunits'
		t.par.fontsize.expr = S + size
		rgb(t, 'fontcolor', color)
		t.par.fontalpha = alpha
		t.par.bgalpha = 0
		t.par.alignx = alignx
		t.par.aligny = 'center'
		t.par.alignymode = 'bbox'
		t.par.scaletofit = 'onlyshrink'
		t.par.clickthrough = True
		t.par.textpaddingl = 2
		t.par.alignorder = order
		if expr:
			t.par.text.expr = expr
		elif txt is not None:
			t.par.text = txt
		t.viewer = True
		return t

	def button(p, action, label, accent=False, order=0):
		b = box(p, 'btn_' + action, h=S + 'Buttonh', bg='Accent' if accent else 'Panelalt', order=order)
		b.par.bgalpha.expr = 'me.panel.inside * 0.25 + 0.75 - me.panel.select * 0.3'
		b.par.borderaalpha = 0
		lab = text(b, 'label', label, alignx='center', color='Bg' if accent else 'Ink', bold=accent)
		lab.par.alignymode = 'bbox'
		return b

	def progress(p, name, expr, order=0):
		track = box(p, name, h=6, bg='Panelalt', order=order)
		fill = box(track, 'fill', bg='Accent')
		fill.par.hmode = 'anchors'
		fill.par.leftanchor = 0
		fill.par.rightanchor.expr = 'max(0.0, min(1.0, %s))' % expr
		fill.par.vmode = 'fill'
		return track

	def row(p, name, order=0, h=None):
		r = box(p, name, align='horizlr', h=h if h is not None else S + 'Buttonh', bg=None, order=order)
		r.par.spacing.expr = S + 'Gap'
		return r

	# ---------------------------------------------------------------- root + pars
	root = host.op('esop_ui') or host.create(containerCOMP, 'esop_ui')
	root.par.parentshortcut = 'esopui'
	root.viewer = True
	if root.par['Bgr'] is None:
		st = root.appendCustomPage('Style')
		for name, val in (('Bg', (0.075, 0.08, 0.09)), ('Panel', (0.12, 0.13, 0.145)),
						  ('Panelalt', (0.19, 0.2, 0.225)), ('Ink', (0.92, 0.93, 0.95)),
						  ('Accent', (0.98, 0.6, 0.2)), ('Good', (0.45, 0.85, 0.55))):
			p = st.appendRGB(name, label=name)
			for par, v in zip(p, val):
				par.default = v
				par.val = v
		g = root.appendCustomPage('Geom')
		for name, val in (('Headerh', 52), ('Footerh', 26), ('Sidebarw', 380), ('Buttonh', 30),
						  ('Gap', 8), ('Pad', 14), ('Fontsize', 13), ('Fontsmall', 11),
						  ('Fonttitle', 20)):
			p = g.appendInt(name, label=name)[0]
			p.default = val
			p.val = val
	tg = next((pg for pg in root.customPages if pg.name == 'Targets'), None) or root.appendCustomPage('Targets')
	for kind, name, label in (('COMP', 'Alignop', 'Align OP'), ('COMP', 'Trainop', 'Train OP'),
							  ('COMP', 'Splatinop', 'Splat In OP'), ('COMP', 'Viewcomp', 'Source Switch COMP'),
							  ('TOP', 'Viewtop', 'Viewer TOP'), ('COMP', 'Cameraop', 'Viewer Camera')):
		if root.par[name] is None:
			getattr(tg, 'append' + kind)(name, label=label)
	root.par.w = 1280
	root.par.h = 900
	root.par.align = 'verttb'
	for c in 'rgb':  # the root reads its own pars (parent.esopui resolves only from descendants)
		root.par['bgcolor' + c].expr = 'me.par.Bg' + c
	root.par.bgalpha = 1
	for p, v in (('resizecomp', '.'), ('repocomp', '.')):
		root.par[p].mode = ParMode.CONSTANT
		root.par[p].val = v

	A, T = S + 'Alignop.eval()', S + 'Trainop.eval()'

	def short(e):  # last two path components: long absolute paths are unreadable in a card
		return "('/'.join((%s).replace(chr(92), '/').rstrip('/').split('/')[-2:]))" % e

	# ---------------------------------------------------------------- header
	header = box(root, 'header', align='horizlr', h=S + 'Headerh', bg='Panel', order=0)
	for m in ('l', 'r'):
		header.par['margin' + m].expr = S + 'Pad'
	text(header, 'title', 'ESOP', size='Fonttitle', color='Accent', bold=True, w=90, order=0)
	text(header, 'subtitle', 'Easy Splat Operators  -  photos > alignment > training > splat',
		 size='Fontsmall', alpha=0.6, order=1)

	if root.par['Workflowstatus'] is None:
		root.appendCustomPage('Workflow').appendStr('Workflowstatus')[0].val = 'Create the workflow to get started'
	setup = box(root, 'setup', align='horizlr', h=44, bg='Panel', order=0.5)
	button(setup, 'createworkflow', 'Create / connect workflow', accent=True, order=0).par.w = 240
	setup.op('btn_createworkflow').par.hmode = 'fixed'
	text(setup, 'status', expr=S + 'Workflowstatus.eval()', size='Fontsmall', order=1)

	# ---------------------------------------------------------------- body
	body = box(root, 'body', align='horizlr', bg=None, order=1)
	side = box(body, 'sidebar', align='verttb', w=S + 'Sidebarw', bg=None, order=0)
	for m in ('l', 'r', 't', 'b'):
		side.par['margin' + m].expr = S + 'Pad'
	side.par.spacing.expr = S + 'Pad'

	def card(name, title, order):
		c = box(side, name, align='verttb', bg='Panel', order=order)
		for m in ('l', 'r', 't', 'b'):
			c.par['margin' + m].expr = S + 'Pad'
		c.par.spacing.expr = S + 'Gap'
		c.par.vmode = 'fixed'
		text(c, 'title', title, bold=True, color='Accent', h=22, order=0)
		return c

	# 1 align
	ca = card('card_align', '1  Align photos', 0)
	ca.par.h = 206
	text(ca, 'images', expr="('Photos: ' + (%s or '(choose a folder)')) if %s else 'Align OP not set'" % (short(A + '.par.Images.eval()'), A),
		 size='Fontsmall', alpha=0.75, h=18, order=1)
	r = row(ca, 'buttons', order=2)
	button(r, 'browseimages', 'Photos folder', order=0)
	button(r, 'align', 'Align', accent=True, order=1)
	button(r, 'alignstop', 'Stop', order=2)
	progress(ca, 'progress', '%s.par.Progress.eval() if %s else 0' % (A, A), order=3)
	text(ca, 'status', expr="('%%s  %%s  -  %%d / %%d photos  -  %%s points  -  %%.2f px' %% (%s.par.Phase.eval(), %s.par.Stage.eval(), %s.par.Registered.eval(), %s.par.Imagecount.eval(), format(%s.par.Points.eval(), ','), %s.par.Reproj.eval())) if %s else ''" % (A, A, A, A, A, A, A),
		 size='Fontsmall', h=18, order=4)
	text(ca, 'message', expr="%s.par.Message.eval() if %s else ''" % (A, A), size='Fontsmall', alpha=0.55, h=18, order=5)

	# 2 train
	ct = card('card_train', '2  Train the splat', 1)
	ct.par.h = 244
	text(ct, 'scene', expr="('Dataset: ' + (%s or '(use the aligned dataset)')) if %s else 'Train OP not set'" % (short(T + '.par.Scene.eval()'), T),
		 size='Fontsmall', alpha=0.75, h=18, order=1)
	r = row(ct, 'buttons', order=2)
	button(r, 'browsescene', 'Dataset', order=0)
	button(r, 'train', 'Train', accent=True, order=1)
	button(r, 'pause', 'Pause', order=2)
	button(r, 'trainstop', 'Stop', order=3)
	progress(ct, 'progress', '(%s.par.Step.eval() / max(1, %s.par.Total.eval())) if %s else 0' % (T, T, T), order=3)
	text(ct, 'status', expr="('%%s  -  step %%d / %%d  -  %%.1f it/s' %% (%s.par.Phase.eval(), %s.par.Step.eval(), %s.par.Total.eval(), %s.par.Itpersec.eval())) if %s else ''" % (T, T, T, T, T),
		 size='Fontsmall', h=18, order=4)
	text(ct, 'stats', expr="('%%s Gaussians  -  PSNR %%.2f dB  -  loss %%.4f' %% (format(%s.par.Gaussians.eval(), ','), %s.par.Psnr.eval(), %s.par.Loss.eval())) if %s else ''" % (T, T, T, T),
		 size='Fontsmall', alpha=0.75, h=18, order=5)
	text(ct, 'transport', expr="('Transport: %%s  -  resolution: %%s' %% (%s.par.Transport.eval(), %s.par.Downsample.eval())) if %s else ''" % (T, T, T),
		 size='Fontsmall', alpha=0.55, h=18, order=6)

	# 3 view
	cv = card('card_view', '3  View and export', 2)
	cv.par.vmode = 'fill'
	r = row(cv, 'buttons', order=1)
	button(r, 'showlive', 'Live', order=0)
	button(r, 'showtrained', 'Trained PLY', order=1)
	button(r, 'loadply', 'Open PLY / SPZ', order=2)
	r2 = row(cv, 'buttons2', order=2)
	button(r2, 'frame', 'Frame scene', order=0)
	button(r2, 'openfolder', 'Open dataset folder', order=1)
	text(cv, 'ply', expr="('PLY: ' + (%s or '-')) if %s else ''" % (short(T + '.par.Outputply.eval()'), T), size='Fontsmall', alpha=0.55, h=18, order=3)
	text(cv, 'source', expr="('Source: ' + %s.par.Source.eval()) if (%s and %s.par['Source'] is not None) else ''" % (S + 'Viewcomp.eval()', S + 'Viewcomp.eval()', S + 'Viewcomp.eval()'),
		 size='Fontsmall', alpha=0.55, h=18, order=4)

	viewer = box(body, 'viewer', bg='Bg', order=1)
	viewer.par.top.expr = S + 'Viewtop.eval()'
	viewer.par.topfill = 'best'
	for m in ('r', 't', 'b'):
		viewer.par['margin' + m].expr = S + 'Pad'

	# ---------------------------------------------------------------- footer
	footer = box(root, 'footer', align='horizlr', h=S + 'Footerh', bg='Panel', order=2)
	for m in ('l', 'r'):
		footer.par['margin' + m].expr = S + 'Pad'
	text(footer, 'status', expr="'ESOP  -  alignment: %s  -  training: %s' % ((" + A + ".par.Phase.eval() or '-') if " + A + " else '-', (" + T + ".par.Phase.eval() or '-') if " + T + " else '-')",
		 size='Fontsmall', alpha=0.6, order=0)

	# ---------------------------------------------------------------- logic
	ext = root.op('ui_ext') or root.create(textDAT, 'ui_ext')
	ext.par.language = 'python'
	ext.text = open(src + '/ui_ext.py', encoding='utf-8').read()
	ext.nodeX, ext.nodeY = -600, 0
	root.par.ext0object = "op('./ui_ext').module.ESOPUIExt(me)"
	root.par.ext0promote = True
	pe = root.op('buttons_exec') or root.create(panelexecuteDAT, 'buttons_exec')
	pe.nodeX, pe.nodeY = -600, -150
	pe.text = ("# ESOP ui: every btn_* panel -> ESOPUIExt.Click\n"
			   "def onOffToOn(panelValue):\n"
			   "\tparent.esopui.ext.ESOPUIExt.Click(panelValue.owner)\n"
			   "\treturn\n")
	# OP pars on a DAT resolve from its parent: 'body/...' (no './', which would mean inside the DAT)
	pe.par.panels = ' '.join(root.relativePath(b).lstrip('./') for b in root.findChildren(name='btn_*'))
	pe.par.panelvalue = 'lselect'  # left button: not gated by uvbuttons
	pe.par.offtoon = True
	root.par.reinitextensions.pulse()

	# network mirrors panel: children laid out top->bottom / left->right
	for c in [root] + root.findChildren(type=containerCOMP):
		kids = sorted([k for k in c.findChildren(depth=1, type=COMP) if k.par['alignorder'] is not None], key=lambda k: k.par.alignorder.eval())
		vertical = c.par.align.eval() in ('verttb', 'vertbt')
		for i, k in enumerate(kids):
			k.nodeX, k.nodeY = (0, -150 * i) if vertical else (200 * i, 0)
	for o in [root] + root.findChildren(type=containerCOMP):
		o.resetNodeSize()
	for panel in root.findChildren(type=COMP):
		if panel.par['resizecomp'] is not None:
			panel.par.resizecomp = panel
			panel.par.repocomp = panel
	return root

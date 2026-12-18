"""ESOP align :: add the video-input pars and the `movie_in` input to an esop_align COMP.

Idempotent: safe to run any number of times; existing pars keep their values and nothing is
duplicated. Run it from TouchDesigner (textport or a Python call), pointing at this file:

    import runpy
    ns = runpy.run_path(r'<repo>/td/src/esop_align/setup_pars.py')
    ns['setup'](op('/path/to/esop_align'))

or, with this file synced into a Text DAT named setup_pars:

    mod(op('/path/to/setup_pars')).setup(op('/path/to/esop_align'))

Adds
  input page (the one holding Images):  Inputmode, Video, Moviefilein, Samplefps, Maxframes
  info page (the one holding Phase):    Videoprogress, Extractedframes (read only)
  inside the COMP:                      movie_in (In TOP), so a Movie File In TOP can be wired
"""
from td import *

MODES = ['photos', 'video', 'movie']
MODE_LABELS = ['Photos folder', 'Video file', 'Movie File In TOP']


def _page_of(comp, par_name, fallback):
	"""The custom page holding `par_name`, else the page called `fallback` (created if needed)."""
	p = comp.par[par_name]
	if p is not None:
		return p.page
	for page in comp.customPages:
		if page.name == fallback:
			return page
	return comp.appendCustomPage(fallback)


def _ensure(comp, name, append, init=None):
	"""Return par `name`; create it with append() and run init(par) only if it is missing."""
	p = comp.par[name]
	if p is None:
		p = append()[0]
		if init is not None:
			init(p)
	return p


def _default(value):
	def init(p):
		p.default = value
		p.val = value
	return init


def setup(comp):
	if comp is None:
		raise ValueError('setup_pars: pass the esop_align COMP')
	page = _page_of(comp, 'Images', 'Align')
	info = _page_of(comp, 'Phase', 'Info')

	def modes(p):
		p.menuNames = MODES
		p.menuLabels = MODE_LABELS
		_default('photos')(p)

	_ensure(comp, 'Inputmode', lambda: page.appendMenu('Inputmode', label='Input Mode'), modes)

	video = _ensure(comp, 'Video', lambda: page.appendFile('Video', label='Video File'))

	movie = _ensure(comp, 'Moviefilein',
					lambda: page.appendTOP('Moviefilein', label='Movie File In TOP'))

	def fps_range(p):
		p.min = 0.1
		p.clampMin = True
		p.normMin, p.normMax = 0.1, 10
		_default(2.0)(p)

	fps = _ensure(comp, 'Samplefps',
				  lambda: page.appendFloat('Samplefps', label='Sample FPS'), fps_range)

	def frames_range(p):
		p.min = 0
		p.clampMin = True
		p.normMin, p.normMax = 0, 1000
		_default(300)(p)

	limit = _ensure(comp, 'Maxframes',
					lambda: page.appendInt('Maxframes', label='Max Frames (0 = All)'), frames_range)

	# enable expressions are (re)applied on every run, so fixes reach existing COMPs
	video.enableExpr = "me.par.Inputmode == 'video'"
	movie.enableExpr = "me.par.Inputmode == 'movie'"
	fps.enableExpr = "me.par.Inputmode != 'photos'"
	limit.enableExpr = "me.par.Inputmode != 'photos'"
	images = comp.par['Images']
	if images is not None:
		images.enableExpr = "me.par.Inputmode == 'photos'"

	progress = _ensure(comp, 'Videoprogress',
					   lambda: info.appendFloat('Videoprogress', label='Video Extraction'))
	progress.min, progress.max = 0, 1
	progress.clampMin = progress.clampMax = True
	progress.normMin, progress.normMax = 0, 1
	progress.readOnly = True

	extracted = _ensure(comp, 'Extractedframes',
						lambda: info.appendInt('Extractedframes', label='Extracted Frames'))
	extracted.readOnly = True

	# the COMP's first TOP input: o.inputs[0] in ESOPAlignExt.VideoSource
	if comp.op('movie_in') is None:
		node = comp.create(inTOP, 'movie_in')
		others = [c for c in comp.children if c != node]
		node.nodeX = min((c.nodeX for c in others), default=0)
		node.nodeY = max((c.nodeY for c in others), default=0) + 200
		node.viewer = True
	return comp

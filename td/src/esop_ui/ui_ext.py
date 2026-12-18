"""ESOP ui :: ESOPUIExt (extension on esop_ui)

The ESOP workflow panel: Photos -> Align -> Train -> View. It owns no pipeline of its own; it
drives the ESOP operators named by its Targets pars (Alignop, Trainop, Splatinop, Viewcomp,
Viewtop) and shows their Info pars. Every button lands in Click() through one panelexecuteDAT.

The extension also writes the resource monitor (text DAT `resource_monitor`) into the Resourceinfo
par once a second, with run(delayMilliSeconds=): frame callbacks stall while the timeline is paused.
"""

from td import *
import os
import time
import uuid
from pathlib import Path

VIDEO_TYPES = ['mp4', 'mov', 'avi', 'mkv', 'webm', 'm4v']


class ESOPUIExt:
	def __init__(self, ownerComp):
		self.ownerComp = ownerComp
		# One loop per extension instance: a pending run() of a replaced instance sees another
		# token and dies, so re-init never stacks tick loops.
		self._monitorToken = uuid.uuid4().hex
		self._monitor = None
		self._fpsLast = None  # (absTime.frame, monotonic seconds)
		self._scheduleMonitor()

	def __delTD__(self):
		self._monitorToken = None
		if self._monitor is not None:
			self._monitor.close()
			self._monitor = None

	# ------------------------------------------------------------------ resource monitor
	def _scheduleMonitor(self):
		if self._monitorToken is None or not self.ownerComp.valid:
			return
		run("o = args[0]\n"
			"e = getattr(o.ext, 'ESOPUIExt', None) if o.valid else None\n"
			"if e is not None: e._monitorTick(args[1])",
			self.ownerComp, self._monitorToken, delayMilliSeconds=1000)

	def _monitorTick(self, token):
		if token != self._monitorToken or not self.ownerComp.valid:
			return
		try:
			if self.ownerComp.allowCooking:
				self._sampleResources()
		except Exception as e:  # a status line must never kill its own loop
			self._setResourceInfo('Resource monitor error: {}'.format(e))
		finally:
			self._scheduleMonitor()

	def _setResourceInfo(self, text):
		p = self.ownerComp.par['Resourceinfo']
		if p is not None and p.eval() != text:
			p.val = text

	def _sampleResources(self):
		if self.ownerComp.par['Resourceinfo'] is None:
			return  # panel not upgraded yet
		if self._monitor is None:
			dat = self.ownerComp.op('resource_monitor')
			if dat is None or not dat.isDAT:
				self._setResourceInfo('Resource monitor unavailable')
				return
			self._monitor = dat.module.ResourceMonitor()
		self._setResourceInfo(self._monitor.sample(
			fps=self._fps(), td_gpu_mem=self._performValue('gpumemused'), pids=self._processIds()))

	def _performValue(self, name):
		"""A channel of the `perform` CHOP, matched ignoring underscores; None if absent."""
		chop = self.ownerComp.op('perform')
		if chop is None:
			return None
		for c in chop.chans():
			if c.name.replace('_', '').lower() == name:
				return float(c.eval())
		return None

	def _fps(self):
		now = (absTime.frame, time.monotonic())
		last, self._fpsLast = self._fpsLast, now
		fps = self._performValue('fps')
		if fps is None and last is not None and now[1] > last[1]:
			fps = (now[0] - last[0]) / (now[1] - last[1])  # estimate: counts skipped frames too
		return fps

	def _processIds(self):
		"""(label, pid) of the running alignment / training bridge processes."""
		pids = []
		for label, parName, extName in (('Aligner', 'Alignop', 'ESOPAlignExt'),
										('Trainer', 'Trainop', 'ESOPTrainExt')):
			target = self._t(parName)
			if target is None:
				continue
			try:
				ext = getattr(target.ext, extName, None)
				if ext is None:
					continue
				# PROCS is the {session: Popen} global of the extension's module.
				proc = type(ext).__init__.__globals__.get('PROCS', {}).get(ext.Session)
				if proc is not None and proc.poll() is None:
					pids.append((label, proc.pid))
			except Exception as e:  # a broken target operator must not blank the status line
				debug('ESOP UI: no process id from', target.path, e)
		return pids

	# ------------------------------------------------------------------ targets
	def _t(self, name):
		p = self.ownerComp.par[name]
		return p.eval() if p is not None else None

	def _say(self, message):
		p = self.ownerComp.par['Workflowstatus']
		if p is not None:
			p.val = message

	def _alignInput(self):
		"""The align operator if it has the input-mode pars; otherwise say why and return None."""
		a = self._t('Alignop')
		if a is None:
			self._say('Click Create / connect workflow first')
		elif a.par['Inputmode'] is None:
			self._say('This alignment operator has no video input: update esop_align')
		else:
			return a
		return None

	def _setSource(self, value):
		v = self._t('Viewcomp')
		if v is not None and v.par['Source'] is not None:
			v.par.Source = value
		viewport = self.ownerComp.op('body/viewer/camera_viewport')
		if viewport is not None:
			viewport.par.Mode = 'train' if value == 'train' else 'final'

	# ------------------------------------------------------------------ dispatch
	def Click(self, button):
		"""Button panel name -> action (btn_<action>)."""
		action = button.name[4:] if button.name.startswith('btn_') else button.name
		fn = getattr(self, 'Do' + action.capitalize(), None)
		if fn is None:
			debug('ESOP UI: no action for', button.path)
			return
		fn()

	def DoCreateworkflow(self):
		"""Create once, then reconnect the UI to its own portable pipeline."""
		u = self.ownerComp
		pipe = u.op('workflow') or u.create(baseCOMP, 'workflow')
		pipe.nodeX, pipe.nodeY = 500, 0
		pipe.viewer = True
		pipe.allowCooking = True
		page = next((p for p in pipe.customPages if p.name == 'Workflow'), None) or pipe.appendCustomPage('Workflow')
		if pipe.par['Source'] is None:
			p = page.appendMenu('Source')[0]
			p.menuNames = ['train', 'file']; p.menuLabels = ['Live training', 'File']
			p.val = 'file'
		for i, name in enumerate(('esop_align', 'esop_train', 'esop_splat_in', 'esop_splat_render')):
			n = pipe.op(name) or pipe.copy(u.op('templates/' + name), name=name)
			n.allowCooking = True
			n.nodeX, n.nodeY = i * 220, 0
			n.viewer = True
			if n.par['Esoproot'] is not None:
				runtime = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ESOP/runtime-v1'
				n.par.Esoproot = os.path.relpath(str(runtime), project.folder).replace(chr(92), '/')
		# A transparent seed supplies the required POP schema before a user loads data.
		seed = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ESOP/empty.ply'
		if not seed.exists():
			seed.parent.mkdir(parents=True, exist_ok=True)
			props = ['x', 'y', 'z', 'f_dc_0', 'f_dc_1', 'f_dc_2', 'opacity', 'scale_0', 'scale_1', 'scale_2', 'rot_0', 'rot_1', 'rot_2', 'rot_3']
			seed.write_text('ply\nformat ascii 1.0\nelement vertex 1\n' + ''.join('property float ' + p + '\n' for p in props) + 'end_header\n0 0 0 0 0 0 -100 -10 -10 -10 1 0 0 0\n')
		if not pipe.op('esop_splat_in').par.File.eval():
			pipe.op('esop_splat_in').par.File = os.path.relpath(str(seed), project.folder)
		camera = pipe.op('camera') or pipe.create(cameraCOMP, 'camera')
		if not camera.par.tz.eval(): camera.par.tz = 5
		camera.nodeX, camera.nodeY = 660, -180
		camera.viewer = True
		look = pipe.op('camera_target') or pipe.create(nullCOMP, 'camera_target')
		look.nodeX, look.nodeY = 880, -180
		camera.par.lookat = 'camera_target'
		source = pipe.op('source') or pipe.create(switchPOP, 'source')
		source.inputConnectors[0].connect(pipe.op('esop_train').outputConnectors[0])
		source.inputConnectors[1].connect(pipe.op('esop_splat_in').outputConnectors[0])
		source.par.index.expr = "0 if parent().par.Source == 'train' and op('esop_train/out1').numPoints() > 0 else 1"
		source.nodeX, source.nodeY = 440, -180
		render = pipe.op('esop_splat_render')
		render.inputConnectors[0].connect(source)
		render.par.Camera = 'camera'
		out = pipe.op('out') or pipe.create(nullTOP, 'out')
		out.inputConnectors[0].connect(render.outputConnectors[0])
		out.nodeX, out.nodeY = 880, 0
		for name, target in [('Alignop', 'esop_align'), ('Trainop', 'esop_train'), ('Splatinop', 'esop_splat_in'), ('Viewcomp', ''), ('Viewtop', 'out'), ('Cameraop', 'camera')]:
			u.par[name] = './workflow/' + target if target else './workflow'
		panel = u.op('body/viewer')
		viewport = panel.op('camera_viewport') or panel.copy(u.op('templates/esop_camera_viewport'), name='camera_viewport')
		viewport.allowCooking = True
		viewport.par.resizecomp = viewport; viewport.par.repocomp = viewport
		viewport.par.hmode = 'fill'; viewport.par.vmode = 'fill'
		viewport.par.Alignop = pipe.op('esop_align')
		viewport.par.Trainop = pipe.op('esop_train')
		viewport.par.Splatinop = pipe.op('esop_splat_in')
		panel.par.top = ''
		u.par.Viewtop = viewport.op('out1')
		u.par.Cameraop = viewport.op('camera')
		u.par.Workflowstatus = 'Workflow ready: choose photos, a dataset or PLY / SPZ'


	# ------------------------------------------------------------------ input
	def DoSourcephotos(self):
		a = self._alignInput()
		if a is not None:
			a.par.Inputmode = 'photos'
			self.DoBrowseimages()

	def DoBrowsevideo(self):
		a = self._alignInput()
		if a is None:
			return
		path = ui.chooseFile(load=True, fileTypes=VIDEO_TYPES, title='ESOP: video file')
		if path:
			a.par.Video = path
			a.par.Inputmode = 'video'
			self._say('Video selected: click Align')

	def DoUsemovie(self):
		"""Use the wired, selected or already chosen Movie File In TOP, or create one."""
		a = self._alignInput()
		if a is None:
			return
		a.par.Inputmode = 'movie'
		net = a.parent()
		if a.inputs:
			# A wired input overrides the Moviefilein par, so never replace the user's wire.
			movie = a.inputs[0]
			if movie.OPType != 'moviefileinTOP':
				self._say('Align input is wired to {}: wire a Movie File In TOP instead'.format(movie.name))
				return
		else:
			selected = [c for c in net.selectedChildren if c.OPType == 'moviefileinTOP']
			movie = selected[0] if selected else a.par.Moviefilein.eval()
			if movie is None or movie.OPType != 'moviefileinTOP':
				movie = net.op('movie_source')
		if movie is not None and movie.OPType == 'moviefileinTOP':
			a.par.Moviefilein = movie
			self._say('Using {}: click Align'.format(movie.name))
			return
		movie = net.create(moviefileinTOP, 'movie_source')
		movie.par.file = ''  # not TD's default sample image
		movie.nodeX, movie.nodeY = a.nodeX - 220, a.nodeY
		movie.viewer = True
		if a.inputConnectors:
			a.inputConnectors[0].connect(movie)
		a.par.Moviefilein = movie
		path = ui.chooseFile(load=True, fileTypes=VIDEO_TYPES, title='ESOP: movie file')
		if path:
			movie.par.file = path
			self._say('Created {}: click Align'.format(movie.name))
		else:
			self._say('Created {}: choose its file before aligning'.format(movie.name))

	def DoInputsettings(self):
		a = self._t('Alignop')
		if a is None:
			self._say('Click Create / connect workflow first')
		else:
			a.openParameters()

	# ------------------------------------------------------------------ align
	def DoBrowseimages(self):
		a = self._t('Alignop')
		if a is None:
			return
		start = a.par.Images.eval() or project.folder
		path = ui.chooseFolder(title='ESOP: photos folder', start=start)
		if path:
			a.par.Images = path
			if a.par['Inputmode'] is not None:
				a.par.Inputmode = 'photos'

	def DoAlign(self):
		a = self._t('Alignop')
		if a is None:
			self._say('Click Create / connect workflow first')
			return
		# Check the input here: an error raised by the Start pulse only reaches the textport.
		mode = a.par.Inputmode.eval() if a.par['Inputmode'] is not None else 'photos'
		if mode == 'photos':
			images = a.par.Images.eval()
			if not images or not os.path.isdir(images):
				self._say('Choose a photos folder first')
				return
		else:
			try:
				a.ext.ESOPAlignExt.VideoSource()
			except ValueError as e:
				self._say(str(e))
				return
		viewport = self.ownerComp.op('body/viewer/camera_viewport')
		if viewport is not None:
			viewport.par.Mode = 'sfm'
		a.par.Reusesfm = False
		a.par.Start.pulse()
		self._say('Alignment started ({})'.format(mode))

	def DoAlignstop(self):
		a = self._t('Alignop')
		if a is not None:
			a.par.Stop.pulse()

	# ------------------------------------------------------------------ train
	def DoTrain(self):
		a, t = self._t('Alignop'), self._t('Trainop')
		if t is None:
			return
		out = a.par.Output.eval() if a is not None else ''
		if out and os.path.isdir(os.path.join(out, 'sparse')):
			t.par.Scene = out  # the dataset esop_align wrote
		self._setSource('train')
		t.par.Start.pulse()

	def DoBrowsescene(self):
		t = self._t('Trainop')
		if t is None:
			return
		path = ui.chooseFolder(title='ESOP: COLMAP dataset (images/ + sparse/0)',
							   start=t.par.Scene.eval() or project.folder)
		if path:
			t.par.Scene = path

	def DoPause(self):
		t = self._t('Trainop')
		if t is not None:
			(t.par.Resume if t.par.Phase.eval() == 'paused' else t.par.Pause).pulse()

	def DoTrainstop(self):
		t = self._t('Trainop')
		if t is not None:
			t.par.Stop.pulse()

	# ------------------------------------------------------------------ view
	def DoLoadply(self):
		s = self._t('Splatinop')
		if s is None:
			return
		path = ui.chooseFile(load=True, fileTypes=['ply', 'spz'], title='ESOP: splat file')
		if path:
			s.par.File = path
			self._setSource('file')

	def DoShowtrained(self):
		t, s = self._t('Trainop'), self._t('Splatinop')
		if t is None or s is None:
			return
		ply = t.par.Outputply.eval()
		if ply and os.path.exists(ply):
			s.par.File = ply
			self._setSource('file')

	def DoShowlive(self):
		self._setSource('train')

	def DoFrame(self):
		"""Put the viewer camera where one of the aligned cameras was, looking the same way."""
		a, cam = self._t('Alignop'), self._t('Cameraop')
		if a is None or cam is None:
			return
		cams = a.op('out_cameras')
		n = cams.numPoints() if cams is not None else 0
		if not n:
			return
		i = n // 3
		P = cams.points('P', startIndex=i, count=1)[0]
		N = cams.points('N', startIndex=i, count=1)[0]
		allP = cams.points('P', startIndex=0, count=n)  # one camera per point: a few hundred
		ext = [max(p[k] for p in allP) - min(p[k] for p in allP) for k in range(3)]
		reach = max(max(ext), 0.1) * 0.5  # look-at distance ~ half the camera spread
		for c, v in zip('xyz', P):
			cam.par['t' + c] = v
			cam.par['p' + c] = 0
			cam.par['r' + c] = 0
		look = cam.par.lookat.eval() if cam.par['lookat'] is not None else None
		if look is not None:
			for c, p_, n_ in zip('xyz', P, N):
				look.par['t' + c] = p_ + n_ * reach

	def DoOpenfolder(self):
		a = self._t('Alignop')
		path = a.par.Output.eval() if a is not None else ''
		if path and os.path.isdir(path):
			ui.viewFile(path)

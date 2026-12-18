"""ESOP align :: ESOPAlignExt (extension on esop_align)

Photos or a video -> camera poses -> a COLMAP dataset esop_train can train on. Video input
(Inputmode video | movie) is sampled into frames by the bridge first. Launches the ESOP align
bridge (bridge/esop_bridge/align.py, in the ESOP venv) as a separate process. The bridge runs
the structure-from-motion engine (Spirula Studio `spirula sfm auto`, or COLMAP), undistorts to
pinhole, re-gauges to COLMAP's Y-down convention and writes two preview PLYs (TD Y-up) that
`points_in` / `cams_in` load when the run is done.

Progress arrives through the ESOP control block (bridge/esop_bridge/shm.py). State lives in
extension attributes; the Popen handle in the module global PROCS (never saved with the project).
"""

from td import *
import os
import subprocess
import sys
import time

PROCS = {}  # session -> Popen (module global: not pickled into the .toe)


class ESOPAlignExt:
	def __init__(self, ownerComp):
		self.ownerComp = ownerComp
		self.Session = ''
		self.LogPath = ''
		self._ctl = None
		self._statusSeq = 0
		self._shmMod = None

	# ------------------------------------------------------------------ helpers
	def _root(self):
		# Esoproot is stored relative to the project folder; child processes need it absolute.
		root = self.ownerComp.par.Esoproot.eval().rstrip('/\\')
		return os.path.normpath(os.path.join(project.folder, root)) if root else root

	def _shm(self):
		if self._shmMod is None:
			bridge = os.path.join(self._root(), 'bridge')
			if bridge not in sys.path:
				sys.path.insert(0, bridge)
			import importlib
			import esop_bridge.shm as shm
			self._shmMod = importlib.reload(shm)
		return self._shmMod

	def _setInfo(self, **values):
		for name, v in values.items():
			p = self.ownerComp.par[name]
			if p is not None and v is not None and p.eval() != v:
				p.val = v

	def _abs(self, path):
		"""A path par value -> absolute path (relative = relative to the project); '' stays ''."""
		if not path:
			return ''
		path = tdu.expandPath(str(path))
		if not os.path.isabs(path):
			path = os.path.join(project.folder, path)
		return os.path.normpath(path)

	def _close(self):
		if self._ctl is not None:
			try:
				self._ctl.close()
			except Exception:
				pass
		self._ctl = None

	def VideoSource(self):
		"""The video file to sample, or '' in photos mode.

		Movie mode takes the file of the Movie File In TOP wired into the COMP's input, else the
		one named by Moviefilein (the file is decoded by the bridge, not the TOP's pixels).
		"""
		o = self.ownerComp
		mode = o.par.Inputmode.eval() if o.par['Inputmode'] is not None else 'photos'
		if mode == 'photos':
			return ''
		if mode == 'video':
			video = o.par.Video.eval()
		elif mode == 'movie':
			movie = o.inputs[0] if o.inputs else o.par.Moviefilein.eval()
			if movie is None:
				raise ValueError('ESOP Align: connect a Movie File In TOP')
			if movie.OPType != 'moviefileinTOP':
				raise ValueError('ESOP Align: Moviefilein must reference a Movie File In TOP')
			video = movie.par.file.eval()
		else:
			raise ValueError('ESOP Align: unsupported input mode: ' + mode)
		# Resolve TD variables and project-relative paths on the main TD thread.
		video = self._abs(video)
		if not video or not os.path.isfile(video):
			raise ValueError('ESOP Align: choose an existing video file')
		return video

	def DatasetFolder(self):
		"""The dataset the run writes: the Dataset par, else <video folder>/<video name>_esop
		(video input) or <images folder>_esop next to the photos."""
		o = self.ownerComp
		d = self._abs(o.par.Dataset.eval())
		if d:
			return d
		video = self.VideoSource()
		if video:
			return os.path.splitext(video)[0] + '_esop'
		img = self._abs(o.par.Images.eval())
		if os.path.basename(img).lower() == 'images':
			img = os.path.dirname(img)
		return os.path.join(os.path.dirname(img), os.path.basename(img) + '_esop')

	# ------------------------------------------------------------------ commands
	def Start(self):
		self.Stop()
		o = self.ownerComp
		try:
			video = self.VideoSource()
			images = '' if video else self._abs(o.par.Images.eval())
			if not video and not os.path.isdir(images):
				raise ValueError('ESOP Align: Images must be a folder of photos')
		except ValueError as e:  # show it on the Info page too, not only in the textport
			self._setInfo(Phase='failed', Stage='', Progress=0.0, Message=str(e)[:200],
						  Videoprogress=0.0, Extractedframes=0)
			raise
		out = self.DatasetFolder()
		base = o.par.Session.eval() or 'align'
		# milliseconds: a quick Stop/Start must not share the old run's control block
		self.Session = '{}_{}'.format(base, int(time.time() * 1000))
		self._ctl = self._shm().Control(self.Session)
		self._statusSeq = 0
		os.makedirs(out, exist_ok=True)
		venv = ('Scripts', 'python.exe') if sys.platform == 'win32' else ('bin', 'python')
		cmd = [os.path.join(self._root(), '.venv', *venv), '-u', '-m', 'esop_bridge.align',
			   '--out', out, '--session', self.Session,
			   '--engine', o.par.Engine.eval(), '--quality', o.par.Quality.eval(),
			   '--camera-model', o.par.Cameramodel.eval()]
		if video:  # the bridge turns --sequence on by itself for video
			cmd += ['--video', video, '--sample-fps', str(o.par.Samplefps.eval()),
					'--max-frames', str(int(o.par.Maxframes.eval()))]
		else:
			cmd += ['--images', images]
		if o.par.Spirulapath.eval():
			cmd += ['--spirula', o.par.Spirulapath.eval()]
		if o.par.Colmappath.eval():
			cmd += ['--colmap', o.par.Colmappath.eval()]
		if o.par.Sequence.eval():
			cmd += ['--sequence']
		if o.par.Reusesfm.eval():
			cmd += ['--reuse-sfm']
		env = dict(os.environ)
		env['PYTHONPATH'] = os.path.join(self._root(), 'bridge')
		env.pop('PYTHONHOME', None)
		env['PYTHONUTF8'] = '1'  # the log is a file: non-ASCII paths must not break print()
		self.LogPath = os.path.join(out, 'esop_align.log')
		log = open(self.LogPath, 'w')
		PROCS[self.Session] = subprocess.Popen(
			cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
			creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
		log.close()
		self._setInfo(Phase='launching', Stage='', Progress=0.0, Message='', Registered=0, Imagecount=0,
					  Points=0, Reproj=0.0, Output=out, Videoprogress=0.0, Extractedframes=0)
		self._schedule()

	def Stop(self):
		proc = PROCS.pop(self.Session, None)
		if proc is not None and proc.poll() is None:
			if self._ctl is not None:
				self._ctl.commands.write({'cmd': 'stop'})
			run("op(args[0]).ext.ESOPAlignExt._reap(args[1])", self.ownerComp.path, proc, delayMilliSeconds=5000)
			# polling ends here, so the bridge's own "stopped" status would never be read
			self._setInfo(Phase='stopped', Message='stopped')
		self._close()

	def _reap(self, proc):
		if proc.poll() is None:
			proc.kill()

	def OpenLog(self):
		if self.LogPath and os.path.exists(self.LogPath):
			ui.viewFile(self.LogPath)

	def LoadPreview(self):
		"""Point points_in / cams_in at the preview PLYs of the Output dataset."""
		o = self.ownerComp
		out = o.par.Output.eval() or self.DatasetFolder()
		for name, f in (('points_in', 'preview_points.ply'), ('cams_in', 'preview_cameras.ply')):
			path = os.path.join(out, f)
			if os.path.exists(path):
				o.op(name).par.file = path
				o.op(name).par.reload.pulse()

	# Polling: self-rescheduling run() with a millisecond delay, so it also works while the
	# timeline is paused (frame callbacks and delayFrames stall then).
	def _schedule(self):
		run("op(args[0]).ext.ESOPAlignExt._tick(args[1])", self.ownerComp.path, self.Session, delayMilliSeconds=100)

	def _tick(self, session):
		if session != self.Session or self._ctl is None:
			return
		finished = False
		try:
			finished = self.Poll()
		finally:
			if not finished:
				self._schedule()

	def Poll(self):
		"""Read the bridge status; True once the run is over."""
		st = self._ctl.status.read()
		if st and st.get('seq', 0) != self._statusSeq:
			self._statusSeq = st.get('seq', 0)
			self._setInfo(Phase=st.get('phase'), Stage=st.get('stage'), Progress=float(st.get('progress') or 0.0),
						  Videoprogress=float(st.get('videoprogress') or 0.0), Extractedframes=int(st.get('frames') or 0),
						  Message=(st.get('message') or '')[:200], Registered=st.get('registered'),
						  Imagecount=st.get('images'), Points=st.get('points'),
						  Reproj=round(float(st.get('reproj_px') or 0.0), 3))
		proc = PROCS.get(self.Session)
		if proc is None or proc.poll() is None:
			return False
		PROCS.pop(self.Session, None)
		st = self._ctl.status.read() or {}
		phase = st.get('phase')
		if proc.returncode == 0 and phase == 'done':
			self._setInfo(Phase='done', Progress=1.0)
			self.LoadPreview()
		elif phase not in ('failed', 'stopped'):
			self._setInfo(Phase='crashed ({}) - see log'.format(proc.returncode))
		self._close()
		return True

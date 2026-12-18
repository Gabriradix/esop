"""ESOP train :: ESOPTrainExt (extension on esop_train)

Launches the ESOP training bridge (perf-gs, headless, in its own Python venv) as a separate
process and receives its live gaussian snapshots + status over ESOP protocol v3
(bridge/esop_bridge/shm.py). Transport "gpu": the trainer's D3D12 shared buffers are imported
through CUDA (bridge/esop_bridge/gpu_share.py) and copied device-to-device into `snapshot_tex`;
transport "shm": they come through named shared memory. Either way `snapshot_tex` (scriptTOP,
RGBA32F) holds the raw buffers and `decode` (glslPOP) turns them into the ESOP canonical POP.

State lives in extension attributes (never op.store); the Popen handle lives in the module global
PROCS, which is not saved with the project.
"""

import os
import subprocess
import sys
import time

PROCS = {}  # session -> Popen (module global: not pickled into the .toe)

INFO_PARS = ('Phase', 'Step', 'Total', 'Gaussians', 'Itpersec', 'Loss', 'Psnr')


class ESOPTrainExt:
	def __init__(self, ownerComp):
		self.ownerComp = ownerComp
		self.Session = ''
		self.Pending = None
		self.LogPath = ''
		self._ctl = None
		self._statusSeq = 0
		self._shmMod = None
		self._gpuMod = None
		self._imports = {}   # gen -> [CudaImportedBuffer x2]  (gpu transport)
		self._payloads = {}  # shm name -> ShmPayload           (shm transport)
		self._acked = 0
		self.Snap = None

	# ------------------------------------------------------------------ helpers
	def _root(self):
		# Esoproot is stored relative to the project folder; child processes run elsewhere (cwd=runs).
		root = self.ownerComp.par.Esoproot.eval().rstrip('/\\')
		return os.path.normpath(os.path.join(project.folder, root)) if root else root

	def _shm(self):
		if self._shmMod is None:
			bridge = os.path.join(self._root(), 'bridge')
			if bridge not in sys.path:
				sys.path.insert(0, bridge)
			import importlib
			import esop_bridge.shm as shm
			import esop_bridge.gpu_share as gpu_share
			# TD keeps modules across extension reinit: pick up edits of the bridge files.
			shm = importlib.reload(shm)
			gpu_share = importlib.reload(gpu_share)
			self._shmMod = shm
			self._gpuMod = gpu_share
		return self._shmMod

	def _python(self):
		if sys.platform == 'win32':
			return os.path.join(self._root(), '.venv', 'Scripts', 'python.exe')
		return os.path.join(self._root(), '.venv', 'bin', 'python')

	def _transport(self):
		"""Transport par: auto = gpu where this TD can import trainer buffers (Windows+NVIDIA)."""
		t = self.ownerComp.par.Transport.eval()
		if t == 'auto':
			self._shm()
			t = 'gpu' if self._gpuMod.cuda_available() else 'shm'
		return t

	def _close(self):
		handles = [self._ctl] + list(self._payloads.values())
		for bufs in self._imports.values():
			handles += bufs
		for h in handles:
			if h is not None:
				try:
					h.close()
				except Exception:
					pass
		self._imports = {}
		self._payloads = {}
		self._ctl = None
		self._acked = 0

	def _setInfo(self, **values):
		for name, v in values.items():
			p = self.ownerComp.par[name]
			if p is not None and v is not None and p.eval() != v:
				p.val = v

	# ------------------------------------------------------------------ commands
	def Start(self):
		self.Stop()
		scene = self.ownerComp.par.Scene.eval()
		if not scene or not os.path.isdir(scene):
			raise ValueError('ESOP Train: Scene must be a COLMAP folder (images/ + sparse/0/)')
		base = self.ownerComp.par.Session.eval() or 'esop'
		self.Session = '{}_{}'.format(base, int(time.time()))
		shm = self._shm()
		self._ctl = shm.Control(self.Session)
		self._statusSeq = 0
		self.Pending = None
		self.Snap = None
		# Drop the previous run's splat so the live view starts empty.
		self.ownerComp.op('points').par.numpoints = 0
		runs = os.path.join(self._root(), 'runs')
		os.makedirs(runs, exist_ok=True)
		cmd = [self._python(), '-u', '-m', 'esop_bridge.train',
			   '--session', self.Session,
			   '--snapshot-hz', str(self.ownerComp.par.Snapshothz.eval()),
			   '--stream-sh', str(int(self.ownerComp.par.Streamsh.eval())),
			   '--hold',
			   '--transport', self._transport(),
			   '--td-pid', str(os.getpid()),
			   '--', '--scene', scene,
			   '--preset', self.ownerComp.par.Preset.eval(),
			   '--run-name', self.Session]
		ds = self.ownerComp.par.Downsample.eval() if self.ownerComp.par['Downsample'] is not None else 'auto'
		if ds != 'auto':
			cmd += ['--downsample', ds]
		iters = int(self.ownerComp.par.Iters.eval())
		if iters > 0:
			cmd += ['--iters', str(iters)]
		if self.ownerComp.par.Saveply.eval():
			cmd += ['--save-ply']
		env = dict(os.environ)
		env['PYTHONPATH'] = os.path.join(self._root(), 'bridge')
		env.pop('PYTHONHOME', None)
		self.LogPath = os.path.join(runs, self.Session + '.log')
		log = open(self.LogPath, 'w')
		PROCS[self.Session] = subprocess.Popen(
			cmd, cwd=runs, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
			creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
		log.close()
		self._setInfo(Phase='launching', Step=0, Total=0, Gaussians=0, Itpersec=0.0, Loss=0.0, Psnr=0.0,
					  Outputply=os.path.join(runs, 'outputs', 'train', self.Session, 'output.ply'))
		self._schedule()

	# Polling runs as a self-rescheduling run() so it also works while the timeline is paused
	# (Execute DAT frame callbacks and delayFrames runs stall then; delayMilliSeconds does not). It stops when the session is closed.
	def _schedule(self):
		run("op(args[0]).ext.ESOPTrainExt._tick(args[1])", self.ownerComp.path, self.Session, delayMilliSeconds=15)

	def _tick(self, session):
		if session != self.Session or self._ctl is None:
			return
		try:
			self.Poll()
		finally:
			self._schedule()

	def _send(self, cmd):
		if self._ctl is not None:
			self._ctl.commands.write({'cmd': cmd})

	def Pause(self):
		self._send('pause')

	def Resume(self):
		self._send('resume')

	def Stop(self):
		proc = PROCS.pop(self.Session, None)
		if proc is not None and proc.poll() is None:
			self._send('stop')
			# The bridge exits on its own; kill it if it has not answered after ~5 s.
			run("op(args[0]).ext.ESOPTrainExt._reap(args[1])", self.ownerComp.path, proc, delayMilliSeconds=5000)
		self._close()

	def _reap(self, proc):
		if proc.poll() is None:
			proc.kill()

	def OpenLog(self):
		if self.LogPath and os.path.exists(self.LogPath):
			ui.viewFile(self.LogPath)

	# ------------------------------------------------------------------ per frame
	def Poll(self):
		if self._ctl is None:
			return
		shm = self._shm()
		st = self._ctl.status.read()
		if st and st.get('seq', 0) != self._statusSeq:
			self._statusSeq = st.get('seq', 0)
			self._setInfo(Phase=st.get('phase'), Step=st.get('step'), Total=st.get('total'),
						  Gaussians=st.get('gaussians'), Itpersec=round(st.get('it_per_s') or 0.0, 1),
						  Loss=st.get('loss') or 0.0, Psnr=st.get('psnr') or 0.0)
			snap = st.get('snap')
			if snap and snap['seq'] > self._acked:
				self._consume(snap)
		proc = PROCS.get(self.Session)
		if proc is not None and proc.poll() is not None:
			code = proc.returncode
			PROCS.pop(self.Session, None)
			if code != 0:
				self._setInfo(Phase='crashed ({}) - see log'.format(code))

	def _consume(self, snap):
		"""Copy snapshot `snap` into snapshot_tex, acknowledge it, point the decoder at it."""
		shm = self._shm()
		nbytes = snap['rows'] * shm.ROW_BYTES
		if snap['transport'] == 'gpu':
			gen = snap['gen']
			if gen not in self._imports:
				for old in self._imports.values():
					for b in old:
						b.close()
				# Each handle is valid in this process once (the import closes it).
				try:
					self._imports = {gen: [self._gpuMod.CudaImportedBuffer(h, snap['slot_bytes'])
										   for h in snap['handles']]}
				except (OSError, self._gpuMod.CudaError) as e:
					self._acked = snap['seq']  # do not retry every poll
					self._setInfo(Phase='gpu transport failed ({}) - set Transport to shm'.format(e))
					return
			buf = self._imports[gen][snap['slot']]
			self.Pending = ('gpu', buf.ptr, nbytes, snap['rows'], snap['width'])
		else:
			name = snap['shm_name']
			if name not in self._payloads:
				self._payloads = {name: shm.ShmPayload(name, snap['shm_bytes'] - shm.HEADER_BYTES)}
			img = self._payloads[name].read(snap['seq'], snap['rows'])
			if img is None:
				return  # not written yet: next poll
			self.Pending = ('shm', img)
		o = self.ownerComp
		o.op('snapshot_tex').cook(force=True)
		self._ctl.set_ack(snap['seq'])
		self._acked = snap['seq']
		self.Snap = snap
		f = snap['fields']
		o.op('points').par.numpoints = snap['n']
		dec = o.op('decode')
		dec.par.vec1valuex = snap['stride']
		dec.par.vec1valuey = snap['sh_coeffs']
		dec.par.vec1valuez = snap['width']
		dec.par.vec1valuew = snap['sh_words']
		dec.par.vec2valuex = f['mean']
		dec.par.vec2valuey = f['log_scale']
		dec.par.vec2valuez = f['rot_quat']
		dec.par.vec2valuew = f['opacity']
		dec.par.vec3valuex = f['sh0']
		dec.par.vec3valuey = snap['r_filter']
		dec.par.vec3valuez = snap['r_sh']

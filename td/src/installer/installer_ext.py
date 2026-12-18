"""Self-contained ESOP Windows installer. TD API is used only on the main thread.

The payload DAT holds a base64 zip of the runtime (bridge, perf-gs source, Spirula SfM binary),
built by bridge/tools/build_payload.py. The runtime is installed once per payload version:
when a newer .tox carries a different payload, the dialog offers "Update runtime", which
re-extracts the files and re-runs the (fast, cached) dependency install.
Timers use delayMilliSeconds: a paused root timeline stalls frame-based callbacks.
"""
from td import *
import base64
import hashlib
import io
import os
from pathlib import Path
import subprocess
import threading
import urllib.request
import zipfile

UV_URL = 'https://github.com/astral-sh/uv/releases/download/0.9.13/uv-x86_64-pc-windows-msvc.zip'


class ESOPInstaller:
	def __init__(self, ownerComp):
		self.owner = ownerComp
		self.worker = None
		self.result = None
		self.stage = ''
		self.root = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ESOP' / 'runtime-v1'
		self.token = str(id(self))

	# ------------------------------------------------------------------ state
	def PayloadVersion(self):
		text = self.owner.op('payload').text
		return hashlib.sha1(text.encode('ascii', 'ignore')).hexdigest()[:16]

	def InstalledVersion(self):
		try:
			return (self.root / 'payload.version').read_text().strip()
		except OSError:
			return ''

	def State(self):
		"""'ready', 'update' (older runtime installed) or 'missing'."""
		if not (self.root / 'ready.txt').exists():
			return 'missing'
		return 'ready' if self.InstalledVersion() == self.PayloadVersion() else 'update'

	def Configure(self):
		relative = os.path.relpath(str(self.root), project.folder).replace('\\', '/')
		for c in self.owner.op('ESOP_OPS').children:
			if c.par['Esoproot'] is not None:
				c.par.Esoproot = relative
		self.owner.par.Status = 'Ready'

	def _dialog(self, message, label):
		dialog = self.owner.op('installation_dialog')
		dialog.op('message').par.text = message
		dialog.op('accept/label').par.text = label

	# ------------------------------------------------------------------ actions
	def Prompt(self):
		state = self.State()
		dest = '\nDestination: ' + str(self.root)
		if state == 'ready':
			self._dialog('ESOP runtime is installed and up to date.\nClick Continue to connect the operator family.' + dest, 'Continue')
		elif state == 'update':
			self._dialog('This ESOP package carries a newer runtime than the installed one.\n'
						 'Click Update runtime (keeps Python and cached packages).' + dest, 'Update runtime')
		else:
			self._dialog('Install Python 3.11 and all ESOP dependencies.\n'
						 'Internet access and about 3 GB of disk space are required.' + dest, 'Install dependencies')
		self.owner.op('installation_dialog').openViewer()

	def Accept(self):
		if self.worker and self.worker.is_alive():
			return
		if self.State() == 'ready':
			self.Configure()
			self.owner.op('TDFam_create').par.Install = True
			self.owner.op('installation_dialog').closeViewer()
			return
		if os.name != 'nt':
			self._dialog('This package supports Windows x64. On macOS run bridge/tools/setup_esop.py from source.', 'Close')
			return
		payload = self.owner.op('payload').text
		version = self.PayloadVersion()
		self.result = None
		self.stage = 'Starting...'
		self.owner.par.Status = 'Installation in progress...'
		self._dialog('Installing... this can take several minutes the first time.', 'Installing...')
		self.worker = threading.Thread(target=self._install, args=(payload, version), daemon=True)
		self.worker.start()
		self._schedule()

	def Dismiss(self):
		self.owner.op('installation_dialog').closeViewer()

	# ------------------------------------------------------------------ worker (no TD API here)
	def _install(self, payload, version):
		try:
			self.root.mkdir(parents=True, exist_ok=True)
			(self.root / 'ready.txt').unlink(missing_ok=True)
			self.stage = 'Extracting ESOP runtime files...'
			with zipfile.ZipFile(io.BytesIO(base64.b64decode(payload))) as archive:
				archive.extractall(self.root)
			uv = self.root / 'tools' / 'uv.exe'
			uv.parent.mkdir(exist_ok=True)
			if not uv.exists():
				self.stage = 'Downloading the uv package manager...'
				with urllib.request.urlopen(UV_URL, timeout=120) as response:
					data = response.read()
				with zipfile.ZipFile(io.BytesIO(data)) as archive:
					for name in archive.namelist():
						if name.endswith('/uv.exe') or name == 'uv.exe':
							uv.write_bytes(archive.read(name))
			python = self.root / '.venv' / 'Scripts' / 'python.exe'
			steps = []
			if not python.exists():
				steps.append(('Creating the Python 3.11 environment...',
							  [str(uv), 'venv', '--python', '3.11', str(self.root / '.venv')]))
			steps += [
				('Installing the trainer and its packages (largest step)...',
				 [str(uv), 'pip', 'install', '--python', str(python), str(self.root / 'third_party/perf-gs')]),
				('Checking the installation...',
				 [str(python), '-c', 'import trainer, slangpy, numpy, cv2, scipy, PIL, plyfile']),
			]
			with (self.root / 'install.log').open('w', encoding='utf-8') as log:
				for i, (label, command) in enumerate(steps):
					self.stage = '[{}/{}] {}'.format(i + 1, len(steps), label)
					log.write('$ ' + ' '.join(command) + '\n')
					log.flush()
					subprocess.run(command, cwd=self.root, stdout=log, stderr=subprocess.STDOUT, check=True,
								   creationflags=subprocess.CREATE_NO_WINDOW)
			(self.root / 'payload.version').write_text(version + '\n')
			(self.root / 'ready.txt').write_text('ESOP runtime v1\n')
			self.result = (True, 'Installation complete.')
		except Exception as error:
			self.result = (False, str(error))

	# ------------------------------------------------------------------ main-thread polling
	def _schedule(self):
		run("o = args[0] if args[0].valid else None\next = getattr(o.ext, 'ESOPInstaller', None) if o is not None else None\n"
			"if ext is not None and ext.token == args[1]: ext.Poll()",
			self.owner, self.token, delayMilliSeconds=300)

	def Poll(self):
		if self.result is None:
			if self.worker and self.worker.is_alive():
				self.owner.op('installation_dialog/message').par.text = 'Installing...\n' + self.stage + '\nLog: ' + str(self.root / 'install.log')
				self._schedule()
			return
		success, message = self.result
		self.result = None
		if success:
			self.Configure()
			self.owner.op('TDFam_create').par.Install = True
		else:
			self.owner.par.Status = 'Error: retry with Install dependencies'
		self._dialog(message + '\nLog: ' + str(self.root / 'install.log'),
					 'Continue' if success else 'Retry installation')

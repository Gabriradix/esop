# ESOP train :: snapshot_tex callbacks (scriptTOP)
# Uploads the latest snapshot received by ESOPTrainExt. Cooked on demand by
# ESOPTrainExt._consume (cook(force=True)) only when a new snapshot arrived.
#   Pending = ('gpu', device_ptr, nbytes, rows, width): CUDA device-to-device copy, no CPU involved
#   Pending = ('shm', float32 array rows x width x 4): CPU upload (fallback transport)

import numpy


def onSetupParameters(scriptOp):
	return


def onPulse(par):
	return


def onCook(scriptOp):
	pending = scriptOp.parent().ext.ESOPTrainExt.Pending
	if pending is None:
		return
	if pending[0] == 'gpu':
		_, ptr, nbytes, rows, width = pending
		shape = CUDAMemoryShape()
		shape.width = width
		shape.height = rows
		shape.numComps = 4
		shape.dataType = numpy.float32
		scriptOp.copyCUDAMemory(ptr, nbytes, shape)
	else:
		scriptOp.copyNumpyArray(pending[1])
	return

# ESOP train: custom pulse -> extension method

ACTIONS = {'Start': 'Start', 'Pause': 'Pause', 'Resume': 'Resume', 'Stop': 'Stop', 'Openlog': 'OpenLog'}

def onPulse(par):
	getattr(par.owner.ext.ESOPTrainExt, ACTIONS[par.name])()
	return

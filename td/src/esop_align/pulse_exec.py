# ESOP align: custom pulse -> extension method

ACTIONS = {'Start': 'Start', 'Stop': 'Stop', 'Openlog': 'OpenLog', 'Loadpreview': 'LoadPreview'}

def onPulse(par):
	getattr(par.owner.ext.ESOPAlignExt, ACTIONS[par.name])()
	return

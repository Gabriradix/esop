from td import *
# Millisecond delays: a paused root timeline stalls delayFrames and frame callbacks.
def boot():
    parent().ext.ESOPInstaller.Prompt()
def onCreate():
    run("args[0].module.boot() if args[0].valid else None", me, delayMilliSeconds=600)
def onStart():
    onCreate()

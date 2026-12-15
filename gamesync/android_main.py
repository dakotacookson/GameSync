"""Started by the Android app's background service (through Chaquopy)."""
import os


def start(data_dir, syncthing_bin=""):
    """Run the SaveFerry agent and its local web UI. Blocks; call it on a worker thread.
    syncthing_bin: the built-in Syncthing in the app's native-library folder ("" if none)."""
    os.environ["GAMESYNC_DATA"] = data_dir
    if syncthing_bin:
        os.environ["GAMESYNC_SYNCTHING_BIN"] = syncthing_bin
    from . import paths
    paths.move_shared_folder(data_dir)
    from . import agent
    agent.main(open_window_now=False)

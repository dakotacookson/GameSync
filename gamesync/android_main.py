"""Started by the Android app's background service (through Chaquopy)."""
import os


def start(data_dir):
    """Run the GameSync agent and its local web UI. Blocks; call it on a worker thread."""
    os.environ["GAMESYNC_DATA"] = data_dir
    from . import agent
    agent.main(open_window_now=False)

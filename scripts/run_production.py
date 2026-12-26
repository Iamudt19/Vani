"""Prepare an initialized database and launch the public service.

Only the additive runtime schema upgrade runs automatically. The initial data
import remains an explicit operator action and must never run during startup.
"""
import importlib.util
import os
import runpy
import subprocess
import sys
from pathlib import Path


def _maybe_start_livekit(root: Path):
    """Optionally launch the LiveKit + Deepgram worker on the same cloud host.
    Opt in via VANI_RUN_LIVEKIT_WORKER=true so 512MB free instances never OOM.
    """
    required = ('LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET', 'DEEPGRAM_API_KEY')
    if os.environ.get('VANI_RUN_LIVEKIT_WORKER', 'false').lower() != 'true':
        return
    if not all(os.environ.get(k, '').strip() for k in required):
        return
    if importlib.util.find_spec('livekit') is None or importlib.util.find_spec('livekit.agents') is None:
        print('LiveKit env vars set, but livekit-agents is not installed; skipping worker.', flush=True)
        return
    print('Starting LiveKit + Deepgram voice worker…', flush=True)
    subprocess.Popen(
        [sys.executable, str(root / 'server' / 'voice' / 'livekit_agent.py'), 'start'],
        cwd=str(root),
    )


def main():
    root = Path(__file__).resolve().parents[1]
    # Fail closed rather than silently using a local SQLite database on Render.
    # Render supplies these variables through its service Environment settings.
    if os.environ.get('VANI_STORAGE', '').lower() != 'mongodb':
        sys.exit('Set VANI_STORAGE=mongodb for the production service.')
    if not os.environ.get('MONGODB_URI', '').strip():
        sys.exit('Set MONGODB_URI in the service environment.')
    if not os.environ.get('PORT', '').strip():
        sys.exit('Set PORT to run the public service (Render supplies it).')

    os.environ['VANI_SKIP_STARTUP_SETUP'] = '1'
    os.chdir(root)
    # Render's free plan does not provide an interactive Shell. The upgrade is
    # idempotent, requires the initial migration marker, and only adds runtime
    # collections/indexes; it never seeds or replaces hospital records.
    runpy.run_path(str(root / 'scripts' / 'upgrade_runtime.py'), run_name='__main__')
    _maybe_start_livekit(root)
    os.execv(sys.executable, [sys.executable, str(root / 'scripts/serve.py')])


if __name__ == '__main__':
    main()

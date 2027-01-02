"""Core imports every skill to list it, on every system. With pyproj loaded, a program started on macOS can die before
it runs (see ATSTelemetry._projections), and only the Windows skill for truck games needs it."""

import subprocess
import sys

from tests.support import REPO_ROOT


def test_listing_the_skills_does_not_load_pyproj():
    """In a Python of its own: another test may have loaded it here."""
    code = (
        "import sys\n"
        "from services.module_manager import ModuleManager\n"
        "names = [skill.folder_name for skill in ModuleManager.read_available_skills()]\n"
        "assert 'ats_telemetry' in names, names\n"
        "assert 'pyproj' not in sys.modules\n"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]

"""One Tank: Tank holds no tank-patches/ folder. Engine changes land in Tank itself, never as a patch."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_tracked_tank_patches_path():
    tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, check=True, capture_output=True).stdout.decode()
    found = [name for name in tracked.split('\0') if name and 'tank-patches' in Path(name).parts]
    assert found == []


def test_skala_sources_are_read_from_tanks_own_tree():
    import skala_integrated_sources
    assert len(skala_integrated_sources.FILES) == 21
    assert all(str(path).startswith(str(ROOT)) for path in skala_integrated_sources.SOURCES)
    assert str(ROOT / 'tank/skala_runtime.py') in skala_integrated_sources.SOURCES

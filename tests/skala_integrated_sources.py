"""The Skala sources its gate 4, gate 5 and finish tests read, from Tank's own tree.

The file list is the one tank-patches/skala/{finish,gate4,gate5}.patch named; those changes are in
Tank, and the folder is gone (One Tank, 30 Nov 2026).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    'tank/gold.py',
    'tank/skala.py',
    'tank/skala_intake.py',
    'tank/skala_revalidation.py',
    'tank/training.py',
    'tank/main.py',
    'tank/skala_runtime.py',
    'tank/storage.py',
    'tank/training_jobs/run.py',
    'workspace/app/skala/approve-all.tsx',
    'workspace/app/skala/gold/page.tsx',
    'workspace/app/skala/gold/view.tsx',
    'workspace/app/skala/library.ts',
    'workspace/app/skala/page.tsx',
    'workspace/app/skala/view.tsx',
    'tank/skala_jobs.py',
    'workspace/app/api/skala/route.ts',
    'workspace/app/skala/gold/gold.css',
    'workspace/app/skala/request.ts',
    'workspace/app/skala/skala.css',
    'workspace/lib/tank.ts',
)
SOURCES = {str(ROOT / name): (ROOT / name).read_text() for name in FILES}

"""Internal workflow files are independent of desktop report destinations."""
import re
from pathlib import Path

import state_paths


def workflow_dir(run_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', str(run_id)):
        raise ValueError('invalid_workflow_run_id')
    folder = state_paths.workflow_root() / str(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder

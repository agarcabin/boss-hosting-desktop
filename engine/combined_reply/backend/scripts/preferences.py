"""Persistent cloud company/position choices for the fixed desktop config folder."""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _desktop_dir():
    try:
        scripts_root = str(Path(__file__).resolve().parents[3])
        if scripts_root not in sys.path:
            sys.path.append(scripts_root)
        import workspace_paths
        return workspace_paths.desktop_dir()
    except Exception:
        if os.environ.get('BOSS_DESKTOP_DIR'):
            return Path(os.environ['BOSS_DESKTOP_DIR']).expanduser()
        return Path.home() / 'Desktop'


DEFAULT_ROOT = _desktop_dir() / '自动招呼/04 回复配置'
LEGACY_ROOT = _desktop_dir() / '自动招呼/03 岗位配置'
FILE_NAME = '岗位对应关系.json'


class Preferences:
    def __init__(self, root=None):
        self.root = Path(root or DEFAULT_ROOT).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / FILE_NAME
        legacy = LEGACY_ROOT / FILE_NAME
        if (self.root == DEFAULT_ROOT and not self.path.exists()
                and legacy.exists() and legacy != self.path):
            self.path.write_text(legacy.read_text(encoding='utf-8-sig'), encoding='utf-8')
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if data == {}:
                data = {'version': 1, 'accounts': {}}
                self._save(data)
            elif not isinstance(data, dict) or data.get('version') != 1:
                raise ValueError('岗位对应关系文件格式不兼容')
        else:
            data = {'version': 1, 'accounts': {}}
            self._save(data)
        self.data = data

    def _save(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, self.path)

    def flush(self):
        self._save(self.data)

    def _records(self, account):
        return self.data.setdefault('accounts', {}).setdefault(account, {'records': []})

    def get(self, account, boss):
        records = self._records(account).setdefault('records', [])
        exact = [record for record in records if record.get('boss_key') == boss['key']]
        if len(exact) == 1:
            return dict(exact[0])
        same_title = [record for record in records if record.get('boss_title') == boss['title']]
        return dict(same_title[0]) if len(same_title) == 1 else {}

    def company_aliases(self, account):
        return dict(self._records(account).get('company_aliases') or {})

    def set_company_alias(self, account, boss_company, cloud_company):
        if not str(boss_company or '').strip() or not str(cloud_company or '').strip():
            return
        aliases = self._records(account).setdefault('company_aliases', {})
        aliases[str(boss_company).strip()] = str(cloud_company).strip()
        self._save(self.data)

    def update(self, account, boss, cloud_company='', cloud_position='', enabled=False,
               confirmed=False, boss_company='', auto_filled=False, greeting_position=''):
        records = self._records(account).setdefault('records', [])
        records[:] = [record for record in records if record.get('boss_key') != boss['key']]
        records.append({
            'boss_key': boss['key'],
            'boss_title': boss['title'],
            'boss_company': str(boss_company or '').strip(),
            'cloud_company': cloud_company,
            'cloud_position': cloud_position,
            'greeting_position': greeting_position,
            'enabled': bool(enabled),
            'confirmed': bool(confirmed),
            'auto_filled': bool(auto_filled),
            'updated_at': datetime.now(timezone.utc).isoformat(),
        })
        self._save(self.data)

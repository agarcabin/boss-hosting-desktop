"""Controller-owned automatic reply worker. Start in its own process."""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

BACKEND = Path(__file__).resolve().parent / 'backend' / 'scripts'
sys.path.insert(0, str(BACKEND))

import reply
from company_match import require_target
from daily import current_mapping, fingerprint, normalize_inventory, today
from daily_controller import verify_draft, verify_profile
from engine import Store
from lease_guard import owners_alive, process_birth, read_command
from preferences import Preferences


QUIET_SECONDS = 30
RECRUITING_FILETIME_EPOCH = 504911232000000000
NATIVE_PROFILE = {
    'list_class': 'user-list b-scroll-stable',
    'item_class': 'geek-item-wrap',
    'message_root_class': 'conversation-main',
    'message_class': 'message-item',
    'message_text_class': 'text',
    'job_class': 'position-name',
    'name_class': 'name-container',
    'editor_class': 'boss-chat-editor-input',
    'send_class': 'submit',
    'send_name': 'submit',
}


class EndSession(Exception):
    """Stop or the controller process exited."""


class QuietPeriod:
    def __init__(self, seconds=QUIET_SECONDS):
        self.seconds = seconds
        self.reset()

    def reset(self):
        self.work_seen = False
        self.started = None

    def observe(self, healthy, active, now):
        """Return remaining quiet seconds, or None while work/health is uncertain."""
        if active:
            self.work_seen = True
        if not healthy or active:
            self.started = None
            return None
        if not self.work_seen:
            return 0
        if self.started is None:
            self.started = now
        return max(0, math.ceil(self.seconds - (now - self.started)))


def read_optional(path):
    try:
        return reply.load(path)
    except FileNotFoundError:
        return {}


def binding_from_recruiting(path):
    data = reply.load(path)
    pid, hwnd = data.get('process_id'), data.get('hwnd')
    name = data.get('chat_title') or data.get('window_title') or 'BOSS直聘'
    stamp = process_birth(pid)
    target = data.get('browser_target')
    if (target not in ('boss_electron', 'codex_iab') or not isinstance(hwnd, int)
            or hwnd <= 0 or not stamp
            or (target == 'codex_iab' and not data.get('chat_title'))
            or str(int(stamp) + RECRUITING_FILETIME_EPOCH) != str(data.get('process_started_ticks'))):
        raise ValueError('无效或过期的当前 BOSS 窗口绑定。')
    return {'version': 2, 'hwnd': hwnd, 'pid': pid, 'birth': stamp, 'chat_title': name}


def same_binding(left, right):
    keys = ('hwnd', 'pid', 'birth', 'chat_title')
    return all(left.get(key) == right.get(key) for key in keys)


class Session:
    def __init__(self, args):
        self.directory = args.session_dir.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.binding_path = args.browser_binding.resolve()
        self.company, self.job = args.company.strip(), args.job.strip()
        self.lease = {'directory': str(self.directory), 'owner_pid': args.owner_pid,
                      'owner_birth': process_birth(args.owner_pid),
                      'worker_pid': os.getpid(), 'worker_birth': process_birth(os.getpid())}
        self.mode = 'mapping'
        self.detail = '正在核对账号和岗位对应'
        self.command_id = str(read_optional(self.directory / 'state.json').get('command_id') or '')
        self.state_path = self.directory / 'state.json'
        self.ready_path = args.prepared_state or (self.directory / 'prepared.json')
        self.store = None
        self.prepared = {}
        self.quiet = QuietPeriod(getattr(args, 'quiet_seconds', QUIET_SECONDS))
        self.pending = self.sent = self.handoff = 0
        self.completed = 0
        self.started = time.monotonic()
        self.initial_counts = {}
        self.turn_initial_counts = {}
        self.mapping_child = None
        self.deferred_action = None
        self.waiting_for_resume = False
        self.last_publish = 0.0
        self.attach_parked = args.parked

    def owner_alive(self):
        return owners_alive(self.lease)

    def next_command(self):
        if not self.owner_alive():
            raise EndSession('运行器已结束')
        data = read_command(self.directory)
        command_id = str(data.get('id') or '')
        return data if command_id and command_id != self.command_id else {}

    def acknowledge(self, command):
        self.command_id = str(command['id'])

    def publish(self, mode, detail, health=None, remaining=None, progress=None, checkpoint=False):
        self.mode, self.detail = mode, detail
        self.last_publish = time.monotonic()
        reply.save(self.state_path, {
            'mode': mode, 'health': health or ('red' if mode == 'blocked'
                else 'yellow' if mode in ('mapping', 'paused') else 'green'),
            'detail': detail, 'command_id': self.command_id, 'pid': os.getpid(),
            'updated_at': time.time(), 'pending': self.pending, 'sent': self.sent,
            'handoff': self.handoff, 'remaining_seconds': remaining, 'progress': progress,
            'can_yield': mode == 'parked', 'safe_checkpoint': mode == 'parked' or checkpoint,
            'account': self.prepared.get('account', ''), 'date': self.prepared.get('date', ''),
            'mapping_version': self.prepared.get('mapping_version', ''),
        })

    def refresh_counts(self, store):
        current = store.status()
        counts = current['counts']
        def count(values, keys):
            return sum(int(values.get(key, 0)) for key in keys)
        keys = ('pending', 'ready', 'sending', 'unknown')
        waiting = store.unread_waiting(self.prepared['account'])
        self.pending = count(counts, keys) + waiting
        self.sent = max(0, counts.get('sent', 0) - self.initial_counts.get('sent', 0))
        manual = current.get('handoff_count', 0)
        self.handoff = max(0, manual - self.initial_counts.get('_handoff', 0))
        self.completed = max(0, count(counts, ('sent', 'manual', 'cancelled', 'stale'))
                             - count(self.turn_initial_counts, ('sent', 'manual', 'cancelled', 'stale')))

    def turn_begin(self, store):
        self.turn_initial_counts = store.status()['counts']
        self.quiet.reset()
        self.started = time.monotonic()

    def update_reply(self, store, healthy, cloud_active, observed_work):
        self.refresh_counts(store)
        if observed_work:
            self.quiet.work_seen = True
        active = bool(self.pending or cloud_active)
        remaining = self.quiet.observe(healthy, active, time.monotonic())
        if remaining == 0:
            return True
        if remaining is not None:
            self.publish('quiet', '等待新消息，随后恢复招呼', remaining=remaining,
                         progress=1 - remaining / self.quiet.seconds)
        else:
            stage = store.setting('overlay_stage') or '正在检查待回复消息'
            estimated = None
            progress = None
            if self.completed and self.pending:
                estimated = max(1, math.ceil((time.monotonic() - self.started)
                                             / self.completed * self.pending))
                progress = self.completed / (self.completed + self.pending)
            self.publish('reply', stage, 'green' if healthy else 'yellow',
                         remaining=estimated, progress=progress)
        return False

    def stop_or_pause_mapping(self):
        command = self.next_command()
        action = command.get('action')
        if action == 'stop':
            self.acknowledge(command)
            raise EndSession('已终止')
        if action == 'pause':
            self.acknowledge(command)
            self.waiting_for_resume = True
            self.publish('paused', '岗位对应已暂停')
        if action == 'resume':
            self.acknowledge(command)
            self.waiting_for_resume = False
            self.publish('mapping', '正在核对账号和岗位对应')
        return self.waiting_for_resume

    def config_for_lease(self):
        cfg = reply.config()
        cfg['_combined_lease'] = dict(self.lease, date=self.prepared.get('date'))
        cfg['native_python'] = str(Path(sys.executable).with_name('python.exe'))
        return cfg

    def saved_mapping(self, inventory=None):
        account = self.prepared.get('account')
        if not account:
            raise ValueError('当前运行尚未取得 BOSS 账号。')
        return current_mapping(reply.STATE, account, inventory)

    def target_mapping(self, mapping, cfg):
        aliases = Preferences(cfg.get('job_config_root') or reply.REPLY_CONFIG_ROOT).company_aliases(
            mapping['account']) if mapping is not None else {}
        return require_target(mapping, self.company, self.job, aliases)

    def verify_prepared(self, *, exact_version=True):
        cfg = self.config_for_lease()
        expected = binding_from_recruiting(self.binding_path)
        if (cfg.get('account') != self.prepared.get('account')
                or self.prepared.get('date') != today()
                or not same_binding(cfg.get('binding') or {}, expected)
                or not same_binding(self.prepared.get('binding') or {}, expected)):
            raise ValueError('账号、日期或窗口已变化，请重新确认本次岗位对应。')
        mapping = self.saved_mapping()
        self.target_mapping(mapping, cfg)
        if exact_version and fingerprint(mapping) != self.prepared.get('mapping_version'):
            raise ValueError('每日岗位对应已变化，请重新确认后继续。')
        return cfg

    def attach(self):
        self.prepared = read_optional(self.ready_path)
        if (self.prepared.get('company'), self.prepared.get('job')) != (self.company, self.job):
            raise ValueError('未找到本次招呼岗位的已核验配置。')
        self.verify_prepared()

    def run_mapping_window(self, inventory_path, settings=False):
        launch = [sys.executable, '-X', 'utf8', str(BACKEND / 'mapping_window.py'),
                  '--inventory', str(inventory_path), '--managed-dir', str(self.directory),
                  '--company', self.company, '--job', self.job]
        if settings:
            launch.append('--settings')
        result_path = self.directory / 'mapping-result.json'
        result_path.unlink(missing_ok=True)
        self.mapping_child = subprocess.Popen(
            launch, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        try:
            while self.mapping_child.poll() is None:
                self.stop_or_pause_mapping()
                if time.monotonic() - self.last_publish >= 2:
                    self.publish(self.mode, self.detail)
                time.sleep(.25)
        finally:
            if self.mapping_child.poll() is None:
                try:
                    self.mapping_child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.mapping_child.terminate()
                    self.mapping_child.wait(timeout=2)
            self.mapping_child = None
        while self.stop_or_pause_mapping():
            time.sleep(.25)
        if read_optional(result_path).get('state') != 'saved':
            raise ValueError('岗位对应窗口已关闭，需要完成目标岗位对应。')

    def prepare(self, settings=False):
        self.publish('mapping', '正在核对账号和岗位对应')
        while self.stop_or_pause_mapping():
            time.sleep(.25)
        config_path = reply.STATE / 'config.json'
        if not config_path.exists():
            reply.save(config_path, reply.defaults())
        cfg = self.config_for_lease()
        cfg['_combined_lease']['date'] = today()
        binding = binding_from_recruiting(self.binding_path)
        old_binding = cfg.get('binding') or {}
        native_binding = reply.Native(cfg).call(
            'bind', window=binding['hwnd'], chat_title=binding['chat_title'])['binding']
        if not same_binding(native_binding, binding):
            raise ValueError('回复窗口与招呼窗口绑定不一致。')
        cfg['binding'] = native_binding
        for key, value in NATIVE_PROFILE.items():
            if not cfg['profile'].get(key):
                cfg['profile'][key] = value
        # Native locators are calibration candidates. Retain calibration only
        # for the same Windows process and the same account and conversation layout.
        if not same_binding(old_binding, binding):
            for key in ('verified', 'stable_ids_verified', 'draft_verified', 'send_verified'):
                cfg['profile'][key] = False
        inventory = normalize_inventory(reply.Native(cfg).call('inventory'))
        if cfg.get('account') != inventory['account']:
            for key in ('verified', 'stable_ids_verified', 'draft_verified', 'send_verified'):
                cfg['profile'][key] = False
        native_runtime = cfg.pop('native_python')
        cfg.pop('_combined_lease', None)
        existing_runtime = read_optional(config_path).get('native_python')
        cfg['native_python'] = existing_runtime if existing_runtime and Path(existing_runtime).is_file() else native_runtime
        cfg['state_dir'] = str(reply.STATE)
        if cfg.get('account') == inventory['account']:
            reply.save(config_path, cfg)
        else:
            reply.switch_account(cfg, inventory['account'])
        self.prepared = {'account': inventory['account'], 'date': inventory['date'],
                         'binding': binding, 'company': self.company, 'job': self.job}
        inventory_path = self.directory / 'inventory.json'
        reply.save(inventory_path, inventory)
        reply.save(self.directory / 'owner.json', self.lease)
        mapping = self.saved_mapping(inventory)
        try:
            self.target_mapping(mapping, cfg)
        except ValueError:
            mapping = None
        if settings or mapping is None:
            self.run_mapping_window(inventory_path, settings=settings)
            mapping = self.saved_mapping(inventory)
        cfg = self.config_for_lease()
        selected = self.target_mapping(mapping, cfg)
        rows = [row for row in mapping['mappings'] if row.get('enabled')]
        cfg['allowed_jobs'] = sorted({row['cloud_project'] for row in rows})
        cfg['job_aliases'] = {row['title']: row['cloud_project'] for row in rows}
        cfg['mode'] = 'cloud'
        cfg['max_rounds'] = 0
        cfg['daily_mapping_file'] = str(reply.STATE / 'daily' /
                                        (today() + '-' + fingerprint(inventory['account'])[:12] + '.json'))
        persisted = dict(cfg)
        persisted.pop('_combined_lease', None)
        persisted['native_python'] = read_optional(config_path).get('native_python') or cfg['native_python']
        reply.save(config_path, persisted)
        self.prepared['mapping_version'] = fingerprint(mapping)
        self.prepared['job_title'] = selected['title']
        self.prepare_inbox(calibrate=True)
        reply.save(self.ready_path, self.prepared)

    def prepare_inbox(self, calibrate=False):
        cfg = self.verify_prepared()
        while self.stop_or_pause_mapping():
            time.sleep(.25)
        reply.Native(cfg).call('prepare_messages')
        account = reply.Native(cfg).call('account').get('account')
        if account != self.prepared['account']:
            raise ValueError('消息页账号与今日岗位盘点账号不一致。')
        if calibrate:
            cfg = verify_profile(cfg)
            cfg = dict(cfg, _combined_lease=dict(self.lease, date=self.prepared['date']),
                       native_python=str(Path(sys.executable).with_name('python.exe')))
            if not cfg['profile'].get('draft_verified'):
                verify_draft(cfg)
        check = reply.doctor(self.config_for_lease())
        if not check['ready_to_send']:
            raise ValueError('回复原生页面未完成校准：' + '；'.join(check['problems']))
        # Fail before granting any greeting slot if the scoped API is unavailable.
        self.cloud = reply.cloud_preflight(self.config_for_lease())

    def poll_listener_command(self, store, finish_pending):
        command = self.next_command()
        action = command.get('action')
        if action == 'stop':
            # The native send has returned before commands are consumed. Only
            # confirm a final ambiguous receipt from the still-selected thread.
            finish_pending()
            self.acknowledge(command)
            store.control('stop')
            raise EndSession('已终止')
        if action == 'pause':
            finish_pending()
            self.acknowledge(command)
            store.control('pause')
            self.quiet.reset()
            self.publish('paused', '回复已暂停', checkpoint=True)
        elif action == 'resume':
            self.acknowledge(command)
            self.verify_prepared()
            store.control('resume')
            self.quiet.reset()
            self.publish('reply', '继续核对消息')
        elif action == 'reply_current':
            self.acknowledge(command)
            if store.setting('control') == 'running':
                store.request_current_reply()
                self.publish('reply', '正在安排优先回复当前会话')
            else:
                self.publish('paused', '恢复运行后可优先回复当前会话', checkpoint=True)
        elif action == 'settings':
            self.acknowledge(command)
            self.deferred_action = action
            return True
        elif action == 'report':
            self.acknowledge(command)
            self.open_report()
            self.publish(self.mode, self.detail)
        if store.setting('control') == 'running':
            self.verify_prepared()
        elif time.monotonic() - self.last_publish >= 2:
            self.publish(self.mode, self.detail, checkpoint=self.mode == 'paused')
        return False

    def open_report(self):
        # A report launcher failure should not interrupt the active reply queue.
        try:
            reply.open_report()
        except Exception:
            self.detail = '回复报告暂时无法打开'

    def idle_commands(self):
        while True:
            command = self.next_command()
            action = command.get('action')
            if action:
                self.acknowledge(command)
                if action == 'stop':
                    raise EndSession('已终止')
                if action == 'pause':
                    self.waiting_for_resume = True
                    self.publish('paused', '回复已暂停', checkpoint=True)
                elif action == 'resume':
                    self.waiting_for_resume = False
                    self.publish('parked', '等待排班安排回复')
                elif action in ('reply', 'reply_current', 'settings') and not self.waiting_for_resume:
                    self.publish('reply' if action != 'settings' else 'mapping', '已接手消息检查')
                    return action
                elif action == 'report':
                    self.open_report()
                    self.publish(self.mode, self.detail, checkpoint=True)
                else:
                    self.publish(self.mode, self.detail, checkpoint=True)
            if time.monotonic() - self.last_publish >= 2:
                self.publish(self.mode, self.detail, checkpoint=True)
            time.sleep(.25)

    def run(self):
        day_lock = reply.ProcessLock('daily-controller.lock')
        with day_lock, reply.ProcessLock():
            if self.attach_parked:
                self.attach()
                first_action = None
            else:
                self.prepare()
                first_action = 'initial'
            self.store = Store(reply.STATE / 'reply.sqlite3', account=self.prepared['account'])
            baseline = self.store.status()
            self.initial_counts = dict(baseline['counts'], _handoff=baseline.get('handoff_count', 0))
            while True:
                if first_action:
                    action, first_action = first_action, None
                else:
                    self.publish('parked', '等待排班安排回复')
                    action = self.idle_commands()
                if action == 'settings':
                    self.prepare(settings=True)
                elif action != 'initial':
                    self.prepare_inbox()
                if action == 'reply_current':
                    self.store.request_current_reply()
                reply.listen(send=True, session=self)
                if self.deferred_action == 'settings':
                    self.deferred_action = None
                    first_action = 'settings'
                    continue
                if self.store.setting('last_error'):
                    raise ValueError(self.store.setting('last_error'))
                # Pure observation of the inbox and any draft. The greeting
                # side may act only once the worker publishes "parked".
                reply.Native(self.config_for_lease()).call('handoff_ready')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session-dir', type=Path, required=True)
    parser.add_argument('--browser-binding', type=Path, required=True)
    parser.add_argument('--company', required=True)
    parser.add_argument('--job', required=True)
    parser.add_argument('--owner-pid', type=int, required=True)
    parser.add_argument('--parked', action='store_true')
    parser.add_argument('--prepared-state', type=Path)
    parser.add_argument('--quiet-seconds', type=int, default=QUIET_SECONDS)
    args = parser.parse_args()
    if args.quiet_seconds <= 0:
        parser.error('--quiet-seconds must be positive')
    session = Session(args)
    try:
        if not session.owner_alive():
            raise EndSession('运行器已结束')
        session.run()
    except EndSession as exc:
        session.publish('stopped', str(exc), checkpoint=True)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__
        session.publish('blocked', detail or '回复执行器异常')
        raise SystemExit(2) from None


if __name__ == '__main__':
    main()

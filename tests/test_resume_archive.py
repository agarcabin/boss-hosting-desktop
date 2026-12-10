import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import candidate_log
import hr_job
import ledger
import overall_review
import report_paths
import report_store
import resume_archive
from test_policy151 import answer, rules


class ResumeArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = ledger.connect(self.root / 'ledger.sqlite3')
        self.addCleanup(self.db.close)
        self.profile = self.root / 'profile.md'
        self.profile.write_text('---\nschema: boss-greeting-profile/v1\ncompany: Sample\nposition: Role\n---\n', encoding='utf-8')
        self.stamp = '2026-11-20T10:00:00+08:00'
        self.db.execute('''INSERT INTO runs(run_id,started_at,deadline_at,target,profile_path,profile_hash,rule_snapshot,
            evaluation_mode,admission_build_id) VALUES (?,?,?,?,?,?,?,?,(SELECT build_id FROM installation_admission WHERE id=1))''',
            ('run',self.stamp,'',10,str(self.profile),'hash','{}','resume'))
        candidate_log.table(self.db)
        report_store.capture(self.db, 'run', self.profile)
        self.db.execute('''INSERT INTO assessments(run_id,candidate_hash,candidate_name,started_at,ended_at,overall_score,
            hard_requirements,decision,pros,cons,electronic_enabled,send_status,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            ('run','candidate','Sample',self.stamp,self.stamp,50,'false','greet','sample','sample',1,'assessed',self.stamp))
        self.runtime = candidate_log.daily_dir(self.root, self.stamp)
        image = self.root / 'resume.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\n' + b'0'*120)
        text = self.root / 'resume.txt'
        text.write_text('虚构简历材料'*30, encoding='utf-8')
        data = self.root / 'resume.json'
        data.write_text('{}', encoding='utf-8')
        self.evidence = dict(image=str(image), ocr_text=str(text), ocr_json=str(data))

    def reviewed(self, text, suitable):
        config = rules(True, True)
        facts = dict(keyword_text=text, read_complete=True)
        req = overall_review.request(config, facts)
        return hr_job.assessment(config, dict(facts, overall_review=answer(req, suitable)))

    def archive(self, result=None, status='assessed'):
        result = result or {}
        image, text, data = candidate_log.archive_resume_files(self.root,self.stamp,'Sample','candidate',self.evidence,
                                                             resume_archive.category(result, status))
        self.image = Path(image)
        self.marked = self.image.with_name(self.image.stem + '-marked.png')
        self.marked.write_bytes(b'marked image')
        self.marked.with_suffix('.json').write_text('{}', encoding='utf-8')
        payload = dict(resume_evidence=dict(image=image, ocr_text=text, ocr_json=data))
        self.db.execute('''UPDATE assessments SET resume_image_path=?,resume_marked_image_path=?,resume_ocr_text_path=?,
            resume_ocr_json_path=?,resume_archive_status='saved',eligibility_json=?,evaluation_input=?,send_status=?''',
            (image,str(self.marked),text,data,json.dumps(result),json.dumps(payload),status))
        return payload

    def row(self):
        return self.db.execute('SELECT * FROM assessments').fetchone()

    def sync(self, status):
        self.db.execute('''INSERT INTO candidates(candidate_hash,project,run_id,status,created_at,updated_at)
            VALUES ('candidate','sample','run',?,?,?) ON CONFLICT(candidate_hash) DO UPDATE SET status=excluded.status''',
            (status,self.stamp,self.stamp))
        with patch('ledger.run_candidate_hash', return_value='candidate'), contextlib.redirect_stdout(io.StringIO()):
            candidate_log.sync(self.db, SimpleNamespace(run='run', candidate_id='candidate', output_root=self.root))

    def test_real_review_results_distinguish_passing_rescue_and_filter(self):
        for text in ('仓管', '仓管 销售'):
            for suitable in (True, False):
                result = self.reviewed(text, suitable)
                for status in ('assessed', 'pending', 'not-sent', 'unknown', 'sent'):
                    expected = ('AI复盘过滤简历' if not suitable else '未招呼简历' if status != 'sent'
                                else 'AI复盘捞回简历' if text == '仓管 销售' else '已招呼简历')
                    with self.subTest(text=text, suitable=suitable, status=status):
                        self.assertEqual(resume_archive.category(result, status), expected)
        self.assertEqual(resume_archive.category({}, 'sent'), '已招呼简历')
        self.assertEqual(resume_archive.category(dict(trigger='coworker_skip'), 'skipped'), '未招呼简历')

    def test_sync_promotes_images_and_repairs_excel_and_live_references(self):
        payload = self.archive(self.reviewed('仓管 销售', True))
        original, marked = self.image, self.marked
        self.db.execute('CREATE TABLE workflow_state(run_id TEXT PRIMARY KEY,payload TEXT)')
        self.db.execute('INSERT INTO workflow_state VALUES (?,?)', ('run',json.dumps(dict(facts=payload))))
        self.sync('sent')
        row = self.row()
        target = self.runtime / '简历图片' / 'AI复盘捞回简历' / original.name
        self.assertEqual(Path(row['resume_image_path']), target)
        self.assertTrue(target.exists())
        self.assertTrue(Path(row['resume_marked_image_path']).exists())
        self.assertTrue(Path(row['resume_marked_image_path']).with_suffix('.json').exists())
        self.assertFalse(original.exists())
        self.assertFalse(marked.exists())
        self.assertEqual(json.loads(row['evaluation_input'])['resume_evidence']['image'], str(target))
        live = json.loads(self.db.execute('SELECT payload FROM workflow_state').fetchone()[0])
        self.assertEqual(live['facts']['resume_evidence']['image'], str(target))
        self.assertTrue(Path(row['resume_ocr_text_path']).is_file())
        report = report_store.destination(self.db,self.root,self.stamp,self.profile)
        wb = load_workbook(report)
        self.addCleanup(wb.close)
        details = wb['详细信息']
        headers = [cell.value for cell in details[1]]
        self.assertEqual(details.cell(2, headers.index('简历图片')+1).value, str(target))
        links = [cell.hyperlink.target for row in wb['候选人简报'] for cell in row if cell.hyperlink]
        self.assertEqual(len(links), 1)
        link = links[0]
        self.assertIn('AI复盘捞回简历', link)
        self.sync('sent')  # Repeated synchronization is idempotent.
        self.assertEqual(self.row()['resume_image_path'], str(target))

    def test_unknown_failed_and_pending_delivery_remain_unsent(self):
        self.archive(self.reviewed('仓管 销售', True))
        for status, reason in (('unknown', '发送结果待核验'), ('not-sent', '发送未成功'), ('pending', '待发送')):
            self.sync(status)
            path = Path(self.row()['resume_image_path'])
            self.assertEqual(path.parent.name, '未招呼简历')
            self.assertTrue(path.is_file())
            self.assertTrue(path.stem.endswith('-原因：' + reason))
        self.sync('sent')  # Manual confirmation can later promote the same evidence.
        self.assertEqual(Path(self.row()['resume_image_path']).parent.name, 'AI复盘捞回简历')

    def test_filter_archive_and_ordinary_success_use_separate_folders(self):
        self.archive(self.reviewed('仓管', False), 'skipped')
        self.assertEqual(self.image.parent.name, 'AI复盘过滤简历')
        self.sync('skipped')
        self.assertEqual(Path(self.row()['resume_image_path']).parent.name, 'AI复盘过滤简历')
        self.assertEqual({path.name for path in self.image.parent.parent.iterdir()}, set(resume_archive.CATEGORIES))
        other = candidate_log.archive_resume_files(self.root,self.stamp,'Other','other',self.evidence,
                                                   resume_archive.category({}, 'sent'))[0]
        self.assertEqual(Path(other).parent.name, '已招呼简历')

    def test_record_automatically_archives_ai_filtered_resume(self):
        self.db.execute('DELETE FROM assessments')
        config = rules(True, True)
        config.update(mode='resume', policy='hr_job', pdf_required=False)
        self.db.execute('UPDATE runs SET rule_snapshot=?', (json.dumps(config),))
        text = '仓管 销售 ' + '虚构简历材料'*30
        Path(self.evidence['ocr_text']).write_text(text, encoding='utf-8')
        facts = dict(keyword_text=text, read_complete=True, resume_evidence=self.evidence)
        req = overall_review.request(config, facts)
        payload = dict(facts, candidate_id='candidate', candidate_name='Sample', decision='skip', overall_score=50,
                       hard_requirements=False, electronic_resume_enabled=True, pros='有仓管经历', cons='复盘不合适',
                       electronic=dict(score=50, evidence='仓管经历，销售扣分'),
                       overall_review=answer(req, False), coworker_progress=dict(state='empty', evidence='明确无记录'))
        recorded = io.StringIO()
        with contextlib.redirect_stdout(recorded):
            candidate_log.record(self.db, SimpleNamespace(run='run', output_root=self.root), payload)
        row = self.row()
        self.assertIsNotNone(row['resume_image_path'], recorded.getvalue())
        self.assertEqual(Path(row['resume_image_path']).parent.name, 'AI复盘过滤简历')
        self.assertEqual(row['resume_archive_status'], 'saved')

    def test_late_resume_archive_uses_confirmed_send_and_review(self):
        result = self.reviewed('仓管 销售', True)
        self.db.execute("UPDATE assessments SET eligibility_json=?,send_status='sent'", (json.dumps(result),))
        with patch('ledger.run_candidate_hash', return_value='candidate'), contextlib.redirect_stdout(io.StringIO()):
            candidate_log.archive_resume(self.db, SimpleNamespace(run='run', candidate_id='candidate', output_root=self.root,
                image=self.evidence['image'], ocr_text=self.evidence['ocr_text'], ocr_json=self.evidence['ocr_json']))
        self.assertEqual(Path(self.row()['resume_image_path']).parent.name, 'AI复盘捞回简历')

    def test_archive_filename_uses_short_job_label(self):
        image, text, data = candidate_log.archive_resume_files(
            self.root, self.stamp, 'Sample', 'candidate', self.evidence,
            '未招呼简历', company='示例制造公司', job_label='测试工', reason='地点不符')
        self.assertEqual(Path(image).name, '示例制造公司-测试工-Sample-candidate-原因：地点不符.png')
        self.assertEqual(Path(text).name, '测试工-Sample-candidate.ocr.txt')
        self.assertEqual(Path(data).name, '测试工-Sample-candidate.ocr.json')

    def test_profile_short_label_uses_job_file_name(self):
        configs = self.root / '自动招呼' / '02 招呼配置'
        folder = configs / '01 示例制造公司'
        folder.mkdir(parents=True)
        profile = folder / '示例普工（电子厂普工）.md'
        profile.write_text('---\nschema: boss-greeting-profile/v1\ncompany: 示例制造公司\nposition: 示例普工\n---\n', encoding='utf-8')
        with patch('report_paths.workspace_paths.configs_dir', return_value=configs):
            self.assertEqual(report_paths.profile_short_label(profile), '示例普工（电子厂普工）')
        self.assertEqual(report_paths.profile_short_label(self.profile), 'Role')

    def test_collision_preserves_all_images_and_recorded_paths(self):
        self.archive()
        self.db.execute("UPDATE assessments SET send_status='sent'")
        target = self.image.parent.parent / '已招呼简历' / self.marked.name
        target.write_bytes(b'existing evidence')
        with self.assertRaisesRegex(ValueError, 'collision'):
            resume_archive.reclassify(self.db, self.row(), self.runtime)
        self.assertTrue(self.image.exists())
        self.assertTrue(self.marked.exists())
        self.assertEqual(self.row()['resume_image_path'], str(self.image))
        self.assertEqual(target.read_bytes(), b'existing evidence')

    def test_database_failure_restores_all_moved_files(self):
        self.archive()
        self.db.execute("UPDATE assessments SET send_status='sent'")
        self.db.execute("CREATE TRIGGER reject_image_update BEFORE UPDATE OF resume_image_path ON assessments BEGIN SELECT RAISE(ABORT,'test write failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            resume_archive.reclassify(self.db, self.row(), self.runtime)
        self.assertTrue(self.image.exists())
        self.assertTrue(self.marked.exists())
        self.assertTrue(self.marked.with_suffix('.json').exists())
        self.assertFalse(list((self.image.parent.parent / '已招呼简历').iterdir()))
        self.assertEqual(self.row()['resume_image_path'], str(self.image))


if __name__ == '__main__':
    unittest.main()

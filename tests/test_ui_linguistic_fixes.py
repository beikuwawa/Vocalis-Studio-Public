"""Linguistic regressions for operation meaning and unchanged dynamic data."""
import unittest

from voicepack_backend import ui_i18n


class LinguisticFixTests(unittest.TestCase):
    def tearDown(self):
        ui_i18n.set_ui_language('zh_CN')

    def test_adopting_script_changes_text_not_the_language_setting(self):
        ui_i18n.set_ui_language('en')
        text = ui_i18n.tr('采用表中正文会更新当前语言文本。音频、剪辑及历史保留，文本改变的旧音频标为待重新生成。')
        self.assertIn('updates the text for the current production language', text)
        self.assertNotIn('updates the current language.', text)

    def test_japanese_task_gate_includes_queued_and_other_unfinished_states(self):
        ui_i18n.set_ui_language('ja')
        for message in ('本项目已有空战合成任务，结束后可继续提交。', '本说话人已有生成任务，完成后可再次生成。'):
            self.assertIn('未完了', ui_i18n.tr(message))
        self.assertEqual(ui_i18n.status_label('queued'), ui_i18n.tr('排队中'))
        self.assertNotEqual(ui_i18n.status_label('queued'), ui_i18n.status_label('running'))

    def test_recoverable_project_removal_does_not_claim_permanent_deletion(self):
        ui_i18n.set_ui_language('ja')
        self.assertNotIn('完全に削除', ui_i18n.tr('移除或删除项目'))
        name = '保存 プロジェクト 用户名称'
        accessible = ui_i18n.tr('移除或删除项目 {value0}', value0=name)
        self.assertIn('履歴から削除', accessible)
        self.assertIn(name, accessible)

    def test_local_file_publication_does_not_mean_public_network_access(self):
        ui_i18n.set_ui_language('ja')
        for source, values in (
            ('正在取消；已验证成功项保留，未完成项不会发布。', {}),
            ('{value_1} 条未发布；其余成功项保留。{value_2}', dict(value_1=1, value_2='raw 原始异常')),
            ('校验已发布内容', {}),
            ('，未就绪 {value_1} 项未发布', dict(value_1=1)),
        ):
            self.assertNotIn('公開', ui_i18n.tr(source, **values))

    def test_model_validation_identifies_project_id_not_a_separate_draft_id(self):
        source = '训练草稿与项目描述 ID 不一致；未覆盖任何记录。'
        ui_i18n.set_ui_language('en')
        self.assertIn("training draft's project ID", ui_i18n.tr(source))
        ui_i18n.set_ui_language('ja')
        self.assertIn('プロジェクトID', ui_i18n.tr(source))

    def test_export_result_spacing_and_dynamic_paths_are_preserved(self):
        ui_i18n.set_ui_language('en')
        path = 'D:/用户 自定义/保存/vws_low.wav'
        result = ui_i18n.tr('导出成功 {value_1} 项，失败 {value_2} 项{value_3}{value_4}。{value_5}',
            value_1=1, value_2=0, value_3='', value_4='', value_5=path)
        self.assertIn('. ' + path, result)
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            self.assertIn(path, ui_i18n.tr('映射清单已保存到：{path}', path=path))

    def test_removed_fragment_templates_do_not_rewrite_unknown_fields_or_logs(self):
        catalog = ui_i18n.load_catalog()
        for source in ('{value_1}请试听后调整并{value_2}。', '{value_1}必须为文字。',
                       '{value_1}最多{value_2}个字符。', '{value_1}含有无效控制字符。'):
            self.assertNotIn(source, catalog)
        for language in ('en', 'ja'):
            ui_i18n.set_ui_language(language)
            for raw in ('用户自定义字段最多80个字符。', 'Third-party: 昵称最多80个字符。',
                        'User 台词 low vws_low.wav GPT-SoVITS'):
                self.assertEqual(ui_i18n.localize_message(raw), raw)

    def test_device_formatting_keeps_technical_identity_and_percent_fields(self):
        values = ('2', '用户GPU Name', '16 GiB', '12.0', 'FP16', ' / BF16')
        source = 'CUDA %s %s · 可用显存 %s · 计算能力 %s · 精度 %s%s'
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            text = ui_i18n.tr(source) % values
            for value in values:
                self.assertIn(value, text)


if __name__ == '__main__':
    unittest.main()

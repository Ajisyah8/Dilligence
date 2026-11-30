from unittest.mock import patch

from odoo.tests import TransactionCase

from ..models.website_sync import _sync_view_translations


class TestDiligenceWebsiteSync(TransactionCase):

    def test_homepages_are_kept_localized_per_website(self):
        sync = self.env['diligence.website.sync']
        websites = self.env['website'].browse([1, 2]).exists()
        self.assertEqual(len(websites), 2)
        for website in websites:
            homepage = self.env['website.page'].search([
                ('website_id', '=', website.id),
                ('url', '=', '/'),
            ], limit=1)
            self.assertTrue(homepage)
            self.assertTrue(sync._is_diligence_homepage_view(homepage.view_id))
            # Homepage HTML is intentionally not mirrored across the English
            # and Indonesian domains.
            sync.sync_view(homepage.view_id, {'arch_db': '<t>localized</t>'})

    def test_cross_website_sync_error_does_not_rollback_view_save(self):
        view = self.env['ir.ui.view'].create({
            'name': 'Website sync save isolation test',
            'type': 'qweb',
            'arch_db': '<t><div>Before</div></t>',
            'website_id': self.env.ref('website.default_website').id,
        })
        sync_model = type(self.env['diligence.website.sync'])

        with patch.object(
            sync_model,
            'sync_view',
            autospec=True,
            side_effect=ValueError('can only parse strings'),
        ):
            view.write({'name': 'Website sync save isolation test - saved'})

        self.assertEqual(view.name, 'Website sync save isolation test - saved')

    def test_cambridge_schedule_view_is_never_overwritten_by_cross_site_sync(self):
        parent = self.env['ir.ui.view'].create({
            'name': 'Cambridge sync isolation parent',
            'type': 'qweb',
            'arch_db': '<t><div id="wrap"/></t>',
        })
        key = 'test.cambridge_schedule_sync_isolation'
        source = self.env['ir.ui.view'].create({
            'name': 'Cambridge sync isolation source',
            'type': 'qweb',
            'key': key,
            'inherit_id': parent.id,
            'arch_db': (
                '<data><xpath expr="//div[@id=\'wrap\']" position="replace">'
                '<div id="wrap"><p>Source text</p></div>'
                '</xpath></data>'
            ),
        })
        target = self.env['ir.ui.view'].create({
            'name': 'Cambridge sync isolation target',
            'type': 'qweb',
            'key': key,
            'inherit_id': parent.id,
            'arch_db': (
                '<data><xpath expr="//div[@id=\'wrap\']" position="replace">'
                '<div id="wrap"><p>Target text</p><p>Saved schedule</p></div>'
                '</xpath></data>'
            ),
        })
        saved_target_arch = target.arch_db

        with patch(
            'odoo.addons.diligence_learning.models.website_sync.CAMBRIDGE_SCHEDULE_VIEW_KEYS',
            {key},
        ):
            result = _sync_view_translations(source, target)

        self.assertFalse(result)
        self.assertEqual(target.arch_db, saved_target_arch)

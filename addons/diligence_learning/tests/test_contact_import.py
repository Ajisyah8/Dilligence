import base64
import io

import xlsxwriter

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase


class TestDiligenceContactImport(TransactionCase):

    def _workbook(self, rows):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = workbook.add_worksheet('Contacts')
        sheet.write_row(0, 0, [
            'Name', 'Email', 'Phone / WhatsApp', 'Job Title', 'Street', 'City',
            'Country Code', 'Language Code', 'Diligence Segment', 'Newsletter Opt-In',
        ])
        for row_index, row in enumerate(rows, start=1):
            sheet.write_row(row_index, 0, row)
        workbook.close()
        return base64.b64encode(output.getvalue())

    def _wizard(self, rows, **kwargs):
        return self.env['diligence.contact.import.wizard'].create({
            'file_name': 'contacts.xlsx',
            'file_data': self._workbook(rows),
            **kwargs,
        })

    def test_import_creates_contact_and_respects_explicit_newsletter_consent(self):
        wizard = self._wizard([[
            'Import Student', 'import-student@example.com', '081234567890',
            'Teacher', 'Main Street', 'Batam', 'ID', 'id_ID', 'student', 'TRUE',
        ]])

        wizard.action_import()

        partner = self.env['res.partner'].search([('email', '=', 'import-student@example.com')])
        self.assertEqual(len(partner), 1)
        self.assertEqual(partner.phone, '081234567890')
        self.assertEqual(partner.city, 'Batam')
        self.assertEqual(partner.diligence_contact_segment, 'student')
        self.assertTrue(partner.diligence_newsletter_opt_in)

    def test_update_duplicate_keeps_empty_cells_and_can_withdraw_newsletter_consent(self):
        partner = self.env['res.partner'].create({
            'name': 'Existing Contact',
            'email': 'existing-contact@example.com',
            'phone': '628123456789',
            'city': 'Batam',
            'diligence_newsletter_opt_in': True,
        })
        wizard = self._wizard([[
            'Updated Contact', 'existing-contact@example.com', '', '', '', '', '', '', '', 'FALSE',
        ]])

        wizard.action_import()

        self.assertEqual(partner.name, 'Updated Contact')
        self.assertEqual(partner.city, 'Batam')
        self.assertFalse(partner.diligence_newsletter_opt_in)

    def test_teacher_import_assigns_segment_and_keeps_generated_referral_code(self):
        teacher_segment = self.env['diligence.contact.segment'].search([
            ('code', '=', 'teacher'),
        ], limit=1)
        if not teacher_segment:
            teacher_segment = self.env['diligence.contact.segment'].create({
                'name': 'Teachers', 'code': 'teacher',
            })
        wizard = self._wizard([[
            'Teacher Import', 'teacher-import@example.com', '081234567891',
            'Mandarin Teacher', '', '', 'ID', 'id_ID', 'teacher', '',
        ]])

        wizard.action_import()

        partner = self.env['res.partner'].search([('email', '=', 'teacher-import@example.com')])
        self.assertEqual(len(partner), 1)
        self.assertEqual(partner.diligence_contact_segment, 'teacher')
        self.assertIn(teacher_segment, partner.diligence_contact_segment_ids)
        self.assertTrue(partner.diligence_referral_code.startswith('DIL'))

    def test_teacher_import_updates_existing_student_without_duplicate(self):
        teacher_segment = self.env['diligence.contact.segment'].search([
            ('code', '=', 'teacher'),
        ], limit=1)
        if not teacher_segment:
            teacher_segment = self.env['diligence.contact.segment'].create({
                'name': 'Teachers', 'code': 'teacher',
            })
        student_segment = self.env.ref('diligence_learning.diligence_contact_segment_student')
        partner = self.env['res.partner'].create({
            'name': 'Existing Teacher Account',
            'email': 'teacher-existing@example.com',
            'phone': '628123456792',
            'diligence_contact_segment': 'student',
            'diligence_contact_segment_ids': [(4, student_segment.id)],
        })
        referral_code = partner.diligence_referral_code
        wizard = self._wizard([[
            'Existing Teacher Account', 'teacher-existing@example.com', '628123456792',
            'English Teacher', '', '', '', '', 'teacher', '',
        ]])

        wizard.action_import()

        self.assertEqual(self.env['res.partner'].search_count([
            ('email', '=', 'teacher-existing@example.com'),
        ]), 1)
        self.assertEqual(partner.diligence_contact_segment, 'teacher')
        self.assertIn(teacher_segment, partner.diligence_contact_segment_ids)
        self.assertNotIn(student_segment, partner.diligence_contact_segment_ids)
        self.assertEqual(partner.diligence_referral_code, referral_code)

    def test_teacher_signup_reuses_imported_contact_and_preserves_teacher_segment(self):
        teacher_segment = self.env['diligence.contact.segment'].search([
            ('code', '=', 'teacher'),
        ], limit=1)
        if not teacher_segment:
            teacher_segment = self.env['diligence.contact.segment'].create({
                'name': 'Teachers', 'code': 'teacher',
            })
        partner = self.env['res.partner'].create({
            'name': 'Imported Teacher Signup',
            'email': 'teacher-signup@example.com',
            'phone': '628123456793',
            'diligence_contact_segment': 'teacher',
            'diligence_contact_segment_ids': [(4, teacher_segment.id)],
        })
        referral_code = partner.diligence_referral_code
        self.env['ir.config_parameter'].sudo().set_param('auth_signup.invitation_scope', 'b2c')
        self.env['ir.config_parameter'].sudo().set_param('diligence.whatsapp.enabled', 'False')

        self.env['res.users'].signup({
            'name': 'Name entered at signup',
            'login': 'teacher-signup@example.com',
            'email': 'teacher-signup@example.com',
            'phone': '+62 8123456793',
            'password': 'teacher-test-password',
        })

        user = self.env['res.users'].search([('login', '=', 'teacher-signup@example.com')])
        self.assertEqual(user.partner_id, partner)
        self.assertEqual(self.env['res.partner'].search_count([
            ('email', '=', 'teacher-signup@example.com'),
        ]), 1)
        self.assertEqual(partner.diligence_contact_segment, 'teacher')
        self.assertIn(teacher_segment, partner.diligence_contact_segment_ids)
        self.assertNotIn(self.env.ref('diligence_learning.diligence_contact_segment_student'), partner.diligence_contact_segment_ids)
        self.assertEqual(partner.diligence_referral_code, referral_code)

    def test_invalid_workbook_row_is_rejected_before_contact_creation(self):
        wizard = self._wizard([
            ['Valid Contact', 'valid-contact@example.com', '', '', '', '', '', '', '', ''],
            ['Invalid Contact', 'not-an-email', '', '', '', '', '', '', '', ''],
        ])

        with self.assertRaises(ValidationError):
            wizard.action_import()

        self.assertFalse(self.env['res.partner'].search([('email', '=', 'valid-contact@example.com')]))

    def test_download_template_builds_a_valid_xlsx_workbook(self):
        content = self.env['diligence.contact.import.wizard']._build_template()
        self.assertTrue(content.startswith(b'PK'))

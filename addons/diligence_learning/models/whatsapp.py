import logging
import re

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.addons.auth_signup.models.res_partner import SignupError

_logger = logging.getLogger(__name__)


class DiligenceWhatsAppService(models.AbstractModel):
    _name = 'diligence.whatsapp.service'
    _description = 'Diligence Evolution WhatsApp Service'

    @api.model
    def _parameter(self, key, default=False):
        return self.env['ir.config_parameter'].sudo().get_param(key, default)

    @api.model
    def normalize_number(self, number):
        value = re.sub(r'[^0-9+]', '', number or '')
        if value.startswith('+'):
            value = value[1:]
        if value.startswith('00'):
            value = value[2:]
        if value.startswith('0'):
            value = self._parameter('diligence.whatsapp.default_country_code', '62') + value[1:]
        return value if len(value) >= 8 else False

    @api.model
    def is_configured(self):
        return all((
            self._parameter('diligence.whatsapp.enabled', 'False').lower() == 'true',
            self._parameter('diligence.whatsapp.api_url'),
            self._parameter('diligence.whatsapp.instance'),
            self._parameter('diligence.whatsapp.api_key'),
        ))

    @api.model
    def send_text(self, number, message):
        if not self.is_configured():
            return {'sent': False, 'skipped': True}
        normalized = self.normalize_number(number)
        if not normalized:
            return {'sent': False, 'skipped': True}
        endpoint = '%s/message/sendText/%s' % (
            self._parameter('diligence.whatsapp.api_url').rstrip('/'),
            self._parameter('diligence.whatsapp.instance'),
        )
        try:
            response = requests.post(
                endpoint,
                json={
                    'number': normalized,
                    'text': message or '',
                    # Evolution does not generate a link card when omitted.
                    # Enable it only for messages that actually contain URLs.
                    'linkPreview': bool(re.search(r'https?://\S+', message or '', re.IGNORECASE)),
                },
                headers={'Content-Type': 'application/json', 'apikey': self._parameter('diligence.whatsapp.api_key')},
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException as error:
            _logger.warning('Evolution API WhatsApp send failed: %s', error.__class__.__name__)
            return {'sent': False, 'error': 'request_failed'}
        return {'sent': True, 'status_code': response.status_code}

    @api.model
    def remove_group_participant(self, group_jid, number):
        """Remove one learner from a configured WhatsApp group via Evolution."""
        if not self.is_configured():
            return {'removed': False, 'skipped': True}
        normalized = self.normalize_number(number)
        if not normalized or not group_jid or not group_jid.endswith('@g.us'):
            return {'removed': False, 'skipped': True}
        endpoint = '%s/group/updateParticipant/%s' % (
            self._parameter('diligence.whatsapp.api_url').rstrip('/'),
            self._parameter('diligence.whatsapp.instance'),
        )
        try:
            response = requests.post(
                endpoint,
                params={'groupJid': group_jid},
                json={'action': 'remove', 'participants': [normalized]},
                headers={'Content-Type': 'application/json', 'apikey': self._parameter('diligence.whatsapp.api_key')},
                timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            _logger.warning('Evolution API WhatsApp group removal failed: %s', error.__class__.__name__)
            return {'removed': False, 'error': 'request_failed'}
        updates = payload.get('updateParticipants') or []
        successful = bool(updates) and all(str(item.get('status')) == '200' for item in updates)
        return {'removed': successful, 'status_code': response.status_code}

    @api.model
    def add_group_participant(self, group_jid, number):
        """Add one verified learner to a package WhatsApp group via Evolution."""
        if not self.is_configured():
            return {'added': False, 'skipped': True}
        normalized = self.normalize_number(number)
        if not normalized or not group_jid or not group_jid.endswith('@g.us'):
            return {'added': False, 'skipped': True}
        endpoint = '%s/group/updateParticipant/%s' % (
            self._parameter('diligence.whatsapp.api_url').rstrip('/'),
            self._parameter('diligence.whatsapp.instance'),
        )
        try:
            response = requests.post(
                endpoint,
                params={'groupJid': group_jid},
                json={'action': 'add', 'participants': [normalized]},
                headers={'Content-Type': 'application/json', 'apikey': self._parameter('diligence.whatsapp.api_key')},
                timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            _logger.warning('Evolution API WhatsApp group addition failed: %s', error.__class__.__name__)
            return {'added': False, 'error': 'request_failed'}
        updates = payload.get('updateParticipants') or []
        successful = bool(updates) and all(str(item.get('status')) in ('200', '201') for item in updates)
        return {'added': successful, 'status_code': response.status_code}

    @api.model
    def render_message(self, template, partner=None, **values):
        """Render a configured message without leaking configuration values."""
        values = dict(values)
        values.setdefault('name', partner.name if partner else '')
        try:
            return (template or '') % values
        except (KeyError, TypeError, ValueError):
            _logger.warning('WhatsApp message template could not be rendered')
            return template or ''

    @api.model
    def queue_payment_confirmation(self, order):
        """Create one delivery per order and send it once after valid payment."""
        delivery = self.env['diligence.whatsapp.delivery'].sudo().search([
            ('sale_order_id', '=', order.id),
            ('kind', '=', 'payment_confirmation'),
        ], limit=1)
        if not delivery:
            group_links = [
                link for link in order.order_line.mapped(
                    'product_template_id.diligence_whatsapp_group_link'
                ) if link
            ]
            group_message = (
                _('\nWhatsApp Community Group: %(link)s', link=group_links[0])
                if group_links else ''
            )
            package = order._diligence_package_lines()[:1].product_template_id
            template = package.diligence_whatsapp_payment_message or (
                'Pembayaran order %(order)s berhasil divalidasi. '
                'Akses paket belajar Anda sudah aktif di Diligence Academy.'
                '%(group_message)s'
            )
            message = self.render_message(
                template,
                order.partner_id,
                order=order.name,
                group_message=group_message,
            )
            if group_message and '%(group_message)s' not in template:
                message = f'{message}{group_message}'
            delivery = self.env['diligence.whatsapp.delivery'].sudo().create({
                'sale_order_id': order.id,
                'partner_id': order.partner_id.commercial_partner_id.id,
                'kind': 'payment_confirmation',
                'message': message,
            })
        return delivery.action_send()


class DiligenceWhatsAppDelivery(models.Model):
    _name = 'diligence.whatsapp.delivery'
    _description = 'Diligence WhatsApp Delivery'
    _order = 'create_date desc'

    partner_id = fields.Many2one('res.partner', required=True, index=True, ondelete='restrict')
    sale_order_id = fields.Many2one('sale.order', index=True, ondelete='set null')
    kind = fields.Selection([
        ('payment_confirmation', 'Payment Confirmation'),
        ('renewal_reminder', 'Package Renewal Reminder'),
        ('survey', 'Bulk Survey'),
        ('test', 'Test'),
    ], required=True, index=True)
    phone = fields.Char(compute='_compute_phone', store=True)
    message = fields.Text(required=True)
    state = fields.Selection([
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('skipped', 'Skipped'),
        ('error', 'Error'),
    ], default='pending', required=True, index=True, copy=False)
    sent_at = fields.Datetime(copy=False, readonly=True)
    error_message = fields.Char(copy=False, readonly=True)

    _payment_delivery_uniq = models.Constraint(
        'unique(sale_order_id, kind)',
        'Only one WhatsApp delivery of each type is allowed per order.',
    )

    @api.depends('partner_id.phone')
    def _compute_phone(self):
        for delivery in self:
            delivery.phone = self.env['diligence.whatsapp.service'].normalize_number(
                delivery.partner_id.phone
            ) if delivery.partner_id else False

    def action_send(self):
        service = self.env['diligence.whatsapp.service'].sudo()
        for delivery in self.filtered(lambda record: record.state not in ('sent',)):
            result = service.send_text(delivery.phone, delivery.message)
            values = {
                'state': 'sent' if result.get('sent') else 'skipped' if result.get('skipped') else 'error',
                'error_message': result.get('error') or False,
                'sent_at': fields.Datetime.now() if result.get('sent') else False,
            }
            delivery.write(values)
        return True


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    diligence_whatsapp_enabled = fields.Boolean(string='Enable Evolution WhatsApp', config_parameter='diligence.whatsapp.enabled')
    diligence_whatsapp_api_url = fields.Char(string='Evolution API URL', config_parameter='diligence.whatsapp.api_url')
    diligence_whatsapp_instance = fields.Char(string='Evolution Instance', config_parameter='diligence.whatsapp.instance')
    diligence_whatsapp_api_key = fields.Char(string='Evolution API Key', config_parameter='diligence.whatsapp.api_key')
    diligence_whatsapp_default_country_code = fields.Char(string='Default Country Code', config_parameter='diligence.whatsapp.default_country_code', default='62')
    diligence_interview_whatsapp_number = fields.Char(
        string="Free Interview WhatsApp Number",
        config_parameter="diligence.whatsapp_number",
        help="Use international format, for example 628123456789. Spaces, +, and a leading 0 are normalized automatically.",
    )
    diligence_contact_course_phone = fields.Char(
        string='Contact Hub: Course Admin (Tanjungpinang)',
        config_parameter='diligence.contact_hub.course_phone',
        help='WhatsApp number for course inquiries in Tanjungpinang, in international format.',
    )
    diligence_contact_payment_phone = fields.Char(
        string='Contact Hub: Payment Admin (Tanjungpinang)',
        config_parameter='diligence.contact_hub.payment_phone',
        help='WhatsApp number for payment support. Leave empty to keep this contact button inactive.',
    )
    diligence_contact_video_phone = fields.Char(
        string='Contact Hub: Video Courses (Ms Sofia)',
        config_parameter='diligence.contact_hub.video_phone',
        help='WhatsApp number for website video course support.',
    )
    diligence_contact_study_phone = fields.Char(
        string='Contact Hub: China Study / Exams (Ms Diana)',
        config_parameter='diligence.contact_hub.study_phone',
        help='WhatsApp number for China study, Cambridge, and TOEFL inquiries.',
    )
    diligence_whatsapp_send_on_payment = fields.Boolean(string='Send Payment Confirmation', config_parameter='diligence.whatsapp.send_on_payment')
    diligence_whatsapp_campaign_batch_limit = fields.Integer(
        string='Campaign Batch Limit', config_parameter='diligence.whatsapp.campaign_batch_limit',
        default=20, help='Maximum campaign recipients processed by one Send Campaign action.',
    )
    diligence_whatsapp_daily_campaign_limit = fields.Integer(
        string='Daily Campaign Limit', config_parameter='diligence.whatsapp.daily_campaign_limit',
        default=100, help='Maximum campaign messages sent by this Odoo instance per day.',
    )
    diligence_whatsapp_campaign_delay_seconds = fields.Integer(
        string='Campaign Delay (Seconds)', config_parameter='diligence.whatsapp.campaign_delay_seconds',
        default=15, help='Delay between campaign messages. Payment and signup messages are not delayed.',
    )
    diligence_whatsapp_campaign_error_threshold = fields.Integer(
        string='Campaign Error Threshold', config_parameter='diligence.whatsapp.campaign_error_threshold',
        default=5, help='Stop a campaign after this many consecutive send errors.',
    )
    # res.config.settings config_parameter fields must use a supported
    # persisted scalar type; Text fields are rejected by Odoo's settings
    # classifier before the form is rendered.
    diligence_whatsapp_signup_message = fields.Char(
        string='Signup Welcome Message',
        config_parameter='diligence.whatsapp.signup_message',
        default='Halo %(name)s, selamat datang di Diligence Academy. Akun Anda berhasil dibuat. Selamat belajar!',
        help='Use %(name)s for the new user name.',
    )
    diligence_whatsapp_test_message = fields.Char(
        string='Test WhatsApp Message',
        config_parameter='diligence.whatsapp.test_message',
        default='Hello %(name)s, this is a test message from Diligence Academy.',
        help='Use %(name)s for the contact name.',
    )
    diligence_whatsapp_payment_message = fields.Char(
        string='Payment Confirmation Message',
        config_parameter='diligence.whatsapp.payment_message',
        default='Pembayaran order %(order)s berhasil divalidasi. Akses paket belajar Anda sudah aktif di Diligence Academy.%(group_message)s',
        help='Available placeholders: %(name)s, %(order)s, and %(group_message)s.',
    )


class ResUsers(models.Model):
    _inherit = 'res.users'

    @api.model
    def _diligence_find_teacher_contact_for_signup(self, values, normalized_phone):
        """Reuse a matching imported teacher contact for a self-service account."""
        Partner = self.env['res.partner'].sudo()
        teacher_domain = [
            '|',
            ('diligence_contact_segment_ids.code', '=', 'teacher'),
            ('diligence_contact_segment', '=', 'teacher'),
        ]
        email = (values.get('email') or values.get('login') or '').strip()
        email_matches = Partner.search(
            teacher_domain + [('email', '=ilike', email)], limit=2,
        ) if email else Partner
        phone_matches = Partner
        if normalized_phone:
            candidates = Partner.search([
                ('phone', 'ilike', normalized_phone[-8:]),
            ], limit=100)
            phone_matches = candidates.filtered(
                lambda partner: (
                    partner.diligence_contact_segment == 'teacher'
                    or 'teacher' in partner.diligence_contact_segment_ids.mapped('code')
                ) and self.env['diligence.whatsapp.service'].sudo().normalize_number(partner.phone)
                == normalized_phone
            )

        if len(email_matches) > 1 or len(phone_matches) > 1:
            raise SignupError(_(
                'More than one teacher contact matches this email or WhatsApp number. '
                'Please contact the academy before creating an account.'
            ))
        if email_matches and phone_matches and email_matches != phone_matches:
            raise SignupError(_(
                'This email and WhatsApp number belong to different teacher contacts. '
                'Please contact the academy before creating an account.'
            ))
        teacher = email_matches or phone_matches
        if teacher and teacher.user_ids:
            raise SignupError(_(
                'A teacher contact already has an account. Please sign in or reset its password.'
            ))
        return teacher

    @api.model
    def signup(self, values, token=None):
        phone = (values.get('phone') or '').strip()
        service = self.env['diligence.whatsapp.service'].sudo()
        normalized_phone = service.normalize_number(phone)
        if not token and not values.get('partner_id'):
            teacher = self._diligence_find_teacher_contact_for_signup(values, normalized_phone)
            if teacher:
                values['partner_id'] = teacher.id
                values['name'] = teacher.name
        result = super().signup(values, token)
        login = result[0] if result else values.get('login')
        user = self.sudo().search([('login', '=', login)], limit=1)
        if not user or not user.partner_id:
            return result
        partner = user.partner_id.sudo()
        partner.write({
            'phone': normalized_phone or phone,
            'diligence_whatsapp_signup_status': 'skipped' if not normalized_phone else 'pending',
            'diligence_whatsapp_signup_error': False,
        })
        student_segment = self.env['diligence.contact.segment'].sudo().search([
            ('code', '=', 'student'), ('active', '=', True),
        ], limit=1)
        default_other_segment = self.env['diligence.contact.segment'].sudo().search([
            ('code', '=', 'other'),
        ], limit=1)
        is_teacher = (
            partner.diligence_contact_segment == 'teacher'
            or 'teacher' in partner.diligence_contact_segment_ids.mapped('code')
        )
        if is_teacher:
            partner._diligence_set_primary_contact_segment('teacher')
        else:
            segment_commands = []
            if default_other_segment and default_other_segment in partner.diligence_contact_segment_ids:
                segment_commands.append((3, default_other_segment.id))
            if student_segment:
                segment_commands.append((4, student_segment.id))
            partner.sudo().with_context(diligence_syncing_segments=True).write({
                'diligence_contact_segment': 'student',
                'diligence_contact_segment_ids': segment_commands,
            })
        if not normalized_phone:
            return result
        params = self.env['ir.config_parameter'].sudo()
        template = params.get_param(
            'diligence.whatsapp.signup_message',
            'Halo %(name)s, selamat datang di Diligence Academy. Akun Anda berhasil dibuat. Selamat belajar!',
        )
        message = template % {'name': partner.name}
        send_result = service.send_text(normalized_phone, message)
        status = 'sent' if send_result.get('sent') else 'skipped' if send_result.get('skipped') else 'error'
        partner.write({
            'diligence_whatsapp_signup_status': status,
            'diligence_whatsapp_signup_error': send_result.get('error') or False,
        })
        _logger.info('Signup WhatsApp welcome result status=%s', status)
        return result


class ResPartner(models.Model):
    _inherit = 'res.partner'

    diligence_whatsapp_signup_status = fields.Selection([
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('skipped', 'Skipped'),
        ('error', 'Error'),
    ], string='Signup WhatsApp Status', copy=False, readonly=True)
    diligence_whatsapp_signup_error = fields.Char(
        string='Signup WhatsApp Error', copy=False, readonly=True,
    )

    def action_diligence_send_whatsapp_test(self):
        self.ensure_one()
        if not self.phone:
            raise UserError(_('Add a WhatsApp number before sending a test message.'))
        message = self.env['ir.config_parameter'].sudo().get_param(
            'diligence.whatsapp.test_message',
            'Hello %(name)s, this is a test message from Diligence Academy.',
        ) % {'name': self.name}
        result = self.env['diligence.whatsapp.service'].sudo().send_text(self.phone, message)
        if result.get('skipped'):
            raise UserError(_('Evolution API is disabled or not configured.'))
        if not result.get('sent'):
            raise UserError(_('The Evolution API request failed. Check the server log.'))
        return True

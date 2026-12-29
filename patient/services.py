import re
import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from audit.services import AuditService
from patient.models import Patient
from users.models import User

CLAIM_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'


# Patients correct these at the desk, where someone can check their documents.
IDENTITY_FIELDS = ('full_name', 'date_of_birth', 'gender')


def normalize_phone(phone):
    """One stored form per number: Bangladeshi numbers as 01XXXXXXXXX, others as +<country code>."""
    raw = str(phone or '').strip()
    digits = re.sub(r'\D', '', raw)
    international = raw.startswith('+')
    if digits.startswith('00'):
        digits, international = digits[2:], True
    if digits.startswith('880') and len(digits) > 10:
        return '0' + digits[3:].lstrip('0')
    if international and digits:
        return f'+{digits}'
    if len(digits) == 10 and digits.startswith('1'):
        return f'0{digits}'
    return digits


class PatientService:
    @staticmethod
    def _explain_integrity_error(error):
        text = str(error)
        if 'patient_unique_identity' in text or 'full_name' in text:
            return ConflictError(
                'A patient with this name, phone, and date of birth already exists.',
                code='duplicate_patient',
            )
        if 'user_id' in text:
            return ConflictError(
                'Patient profile already exists for this user.',
                code='patient_exists',
            )
        return ConflictError('A conflicting patient record already exists.', code='duplicate_patient')

    @staticmethod
    def find_duplicates(phone):
        normalized = normalize_phone(phone)
        if len(normalized) < 4:
            return Patient.objects.none()
        variants = {normalized, f'88{normalized}', f'+88{normalized}'}
        return (
            Patient.objects.select_related('user', 'registered_branch')
            .filter(Q(phone__in=variants) | Q(phone__endswith=normalized))[:10]
        )

    @staticmethod
    @transaction.atomic
    def register(actor, **data):
        data.pop('version', None)
        data['phone'] = normalize_phone(data['phone'])
        reason = data.pop('reason', '')
        confirmed = data.pop('confirm_new', False)
        is_staff_or_admin = actor.is_superuser or actor.role in ('STAFF', 'ADMIN')
        if not is_staff_or_admin:
            if Patient.objects.filter(user=actor).exists():
                raise ConflictError(
                    'Patient profile already exists for this user.',
                    code='patient_exists',
                )
            # The front desk may have spelled the name differently. Twins can share both, so it is only a warning.
            if not confirmed and (
                Patient.objects.filter(phone=data['phone'], date_of_birth=data['date_of_birth'], user__isnull=True)
                .exclude(full_name__iexact=data['full_name'])
                .exists()
            ):
                raise ConflictError(
                    'The hospital may already have a record with this mobile number and date of birth.',
                    code='possible_duplicate',
                )
            data['user'] = actor
        elif not data.get('registered_branch') and getattr(actor, 'branch_id', None):
            data['registered_branch_id'] = actor.branch_id
        try:
            with transaction.atomic():
                patient = Patient.objects.create(**data)
        except IntegrityError as err:
            raise PatientService._explain_integrity_error(err)
        if not is_staff_or_admin:
            patient.user = actor
        AuditService.record(
            actor,
            'patient.registered',
            patient,
            reason=reason,
            branch_id=patient.registered_branch_id,
        )
        return patient

    @staticmethod
    @transaction.atomic
    def update(actor, patient, **data):
        expected_version = data.pop('version', None)
        reason = data.pop('reason', '')
        data.pop('confirm_new', None)
        if 'phone' in data:
            data['phone'] = normalize_phone(data['phone'])

        locked = Patient.objects.select_for_update(of=('self',)).get(pk=patient.pk)
        if expected_version is not None and locked.version != expected_version:
            raise ConflictError(
                'This patient record was updated by someone else. Please reload and try again.',
                code='version_conflict',
                current_version=locked.version,
            )

        changes = AuditService.diff(locked, data)
        if not changes:
            locked.user = patient.user
            locked.registered_branch = patient.registered_branch
            return locked

        if not actor.is_superuser and actor.role == User.PATIENT:
            blocked = [field for field in IDENTITY_FIELDS if field in changes]
            if blocked:
                raise BusinessRuleError(
                    'Your name, date of birth and gender can only be corrected at the reception desk.',
                    code='identity_locked',
                    fields=blocked,
                )

        for field, value in data.items():
            setattr(locked, field, value)
        locked.version += 1
        try:
            with transaction.atomic():
                locked.save()
        except IntegrityError as err:
            raise PatientService._explain_integrity_error(err)

        AuditService.record(
            actor,
            'patient.updated',
            locked,
            changes=changes,
            reason=reason,
            branch_id=locked.registered_branch_id,
        )
        locked.user = patient.user
        locked.registered_branch = data.get('registered_branch', patient.registered_branch)
        return locked

    @staticmethod
    @transaction.atomic
    def issue_claim_code(actor, patient_id):
        try:
            patient = Patient.objects.select_for_update(of=('self',)).get(pk=patient_id)
        except (Patient.DoesNotExist, ValueError):
            raise Http404('Patient not found.')
        if patient.user_id:
            raise BusinessRuleError('This patient already has an online account linked.', code='already_claimed')
        code = ''.join(secrets.choice(CLAIM_ALPHABET) for _ in range(8))
        expires_at = timezone.now() + timedelta(days=2)
        patient.claim_code_hash = make_password(code)
        patient.claim_code_expires = expires_at
        patient.save(update_fields=['claim_code_hash', 'claim_code_expires'])
        AuditService.record(
            actor,
            'patient.claim_code_issued',
            patient,
            branch_id=patient.registered_branch_id,
        )
        return f'{patient.pk}-{code}', expires_at

    @staticmethod
    @transaction.atomic
    def claim(actor, claim_code, date_of_birth):
        if Patient.objects.filter(user=actor).exists():
            raise ConflictError('Patient profile already exists for this user.', code='patient_exists')

        invalid = BusinessRuleError('This claim code is invalid or has expired.', code='invalid_claim_code')
        pk_part, sep, secret = claim_code.strip().upper().partition('-')
        if not sep or not pk_part.isdigit() or len(pk_part) > 9 or not secret:
            raise invalid

        patient = (
            Patient.objects.select_for_update(of=('self',))
            .select_related('registered_branch')
            .filter(
                pk=int(pk_part),
                user__isnull=True,
                claim_code_expires__gt=timezone.now(),
                date_of_birth=date_of_birth,
            )
            .first()
        )
        if not patient or not patient.claim_code_hash or not check_password(secret, patient.claim_code_hash):
            raise invalid

        patient.user = actor
        patient.claim_code_hash = ''
        patient.claim_code_expires = None
        patient.version += 1
        patient.save(update_fields=['user', 'claim_code_hash', 'claim_code_expires', 'version', 'updated_at'])
        AuditService.record(
            actor,
            'patient.claimed',
            patient,
            branch_id=patient.registered_branch_id,
        )
        return patient

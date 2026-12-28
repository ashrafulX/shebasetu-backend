from django.db import IntegrityError, transaction

from api.exceptions import ConflictError
from audit.services import AuditService
from patient.models import Patient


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
    @transaction.atomic
    def register(actor, **data):
        data.pop('version', None)
        reason = data.pop('reason', '')
        is_staff_or_admin = actor.is_superuser or actor.role in ('STAFF', 'ADMIN')
        if not is_staff_or_admin:
            if Patient.objects.filter(user=actor).exists():
                raise ConflictError(
                    'Patient profile already exists for this user.',
                    code='patient_exists',
                )
            data['user'] = actor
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

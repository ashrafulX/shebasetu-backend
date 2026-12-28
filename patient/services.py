from django.db import IntegrityError, transaction

from api.exceptions import ConflictError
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
        return patient

    @staticmethod
    @transaction.atomic
    def update(patient, **data):
        for field, value in data.items():
            setattr(patient, field, value)
        try:
            with transaction.atomic():
                patient.save()
        except IntegrityError as err:
            raise PatientService._explain_integrity_error(err)
        return patient

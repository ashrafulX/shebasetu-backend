from django.db import migrations

from patient.services import normalize_phone


def normalize_phones(apps, schema_editor):
    Patient = apps.get_model('patient', 'Patient')
    for patient in Patient.objects.order_by('pk').only('pk', 'phone', 'full_name', 'date_of_birth').iterator():
        phone = normalize_phone(patient.phone)
        if phone == patient.phone:
            continue
        duplicate = Patient.objects.filter(
            full_name__iexact=patient.full_name, phone=phone, date_of_birth=patient.date_of_birth,
        ).first()
        if duplicate:
            print(f'\n  Patient {patient.pk} looks like a duplicate of {duplicate.pk}; phone left unchanged.')
            continue
        Patient.objects.filter(pk=patient.pk).update(phone=phone)


class Migration(migrations.Migration):

    dependencies = [
        ('patient', '0004_patient_claim_code_expires_patient_claim_code_hash'),
    ]

    operations = [
        migrations.RunPython(normalize_phones, migrations.RunPython.noop),
    ]

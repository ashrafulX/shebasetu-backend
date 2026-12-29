from django.db import migrations


def lowercase_emails(apps, schema_editor):
    User = apps.get_model('users', 'User')
    for user in User.objects.order_by('pk').only('pk', 'email').iterator():
        lowered = user.email.strip().lower()
        if lowered == user.email:
            continue
        if User.objects.filter(email=lowered).exists():
            print(f'\n  User {user.pk} kept its email: another account already uses the lower-case form.')
            continue
        User.objects.filter(pk=user.pk).update(email=lowered)


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0005_user_branch'),
    ]

    operations = [
        migrations.RunPython(lowercase_emails, migrations.RunPython.noop),
    ]

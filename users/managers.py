from django.contrib.auth.base_user import BaseUserManager


class CustomUserManager(BaseUserManager):
    def get_by_natural_key(self, email):
        # Emails are stored in lower case. The exact match first keeps older
        # accounts that differ only by letter case able to sign in.
        return self.filter(email=email).first() or self.get(email=str(email).strip().lower())

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Email must be required!')
        email = email.strip().lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('role', 'ADMIN')

        if not extra_fields.get('is_staff'):
            raise ValueError('Superuser must have is_staff=True')
        if not extra_fields.get('is_superuser'):
            raise ValueError('Superuser must have is_superuser=True')
        return self.create_user(email, password, **extra_fields)

import re

from django.core.exceptions import ValidationError


ALLOWED_EMAIL_DOMAINS = {
    'gmail.com',
    'hotmail.com',
    'outlook.com',
    'live.com',
    'yahoo.com',
    'icloud.com',
    'protonmail.com',
    'zoho.com',
    'aol.com',
    'gmx.com',
    'yandex.com',
    'mail.com',
    'fastmail.com',
    'tutanota.com',
}


def validar_correo(email):
    if not email or '@' not in email or not email.endswith('.com'):
        raise ValidationError('Ingrese un correo válido.')
    domain = email.split('@')[-1].lower()
    if domain not in ALLOWED_EMAIL_DOMAINS:
        raise ValidationError('Ingrese un correo válido.')
    return email


def normalizar_correo(email):
    if not isinstance(email, str):
        raise ValidationError('Ingrese un correo válido.')
    normalized = email.strip().lower()
    return validar_correo(normalized)


def normalizar_telefono(telefono):
    if not isinstance(telefono, str):
        raise ValidationError('Ingresa un teléfono válido de El Salvador.')

    compact = re.sub(r'[\s-]', '', telefono.strip())
    if compact.startswith('+503'):
        compact = compact[4:]
    elif compact.startswith('503'):
        compact = compact[3:]

    if not re.fullmatch(r'[0-9]{8}', compact):
        raise ValidationError('Ingresa un teléfono válido de El Salvador.')
    return f'+503{compact}'


def validar_edad(edad, role):
    if role not in ('paciente', 'doctor'):
        raise ValidationError('No se pudo validar la edad.')
    if isinstance(edad, bool):
        raise ValidationError('Ingresa una edad válida.')

    value = str(edad).strip()
    if not re.fullmatch(r'[0-9]+', value):
        raise ValidationError('Ingresa una edad válida.')

    age = int(value)
    minimum = 18 if role == 'doctor' else 1
    if not minimum <= age <= 120:
        if role == 'doctor':
            raise ValidationError('La edad del especialista debe estar entre 18 y 120 años.')
        raise ValidationError('La edad del paciente debe estar entre 1 y 120 años.')
    return age

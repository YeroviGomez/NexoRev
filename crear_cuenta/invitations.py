from django.contrib.auth.hashers import is_password_usable
from django.core import signing
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.crypto import salted_hmac


INVITATION_TOKEN_SALT = 'crear_cuenta.paciente.invitacion'
INVITATION_FINGERPRINT_SALT = 'crear_cuenta.paciente.invitacion.huella'
INVITATION_TOKEN_MAX_AGE = 60 * 60 * 24 * 7


def _password_fingerprint(usuario):
    return salted_hmac(
        INVITATION_FINGERPRINT_SALT,
        usuario.password,
    ).hexdigest()


def crear_token_invitacion(usuario):
    return signing.dumps(
        {
            'usuario_id': usuario.pk,
            'password_fingerprint': _password_fingerprint(usuario),
        },
        salt=INVITATION_TOKEN_SALT,
        compress=True,
    )


def obtener_usuario_invitacion(token):
    from .models import Usuario

    try:
        payload = signing.loads(
            token,
            salt=INVITATION_TOKEN_SALT,
            max_age=INVITATION_TOKEN_MAX_AGE,
        )
    except (signing.BadSignature, signing.SignatureExpired):
        return None

    if not isinstance(payload, dict) or not isinstance(payload.get('usuario_id'), int):
        return None

    usuario = Usuario.objects.filter(
        pk=payload['usuario_id'],
        role=Usuario.ROLE_PACIENTE,
        is_active=True,
    ).first()
    if (
        not usuario
        or is_password_usable(usuario.password)
        or payload.get('password_fingerprint') != _password_fingerprint(usuario)
    ):
        return None
    return usuario


def construir_url_invitacion(request, usuario):
    return request.build_absolute_uri(
        reverse('invitar_paciente', args=[crear_token_invitacion(usuario)])
    )


def enviar_invitacion_paciente(request, usuario, paciente, doctor):
    from notificaciones.services import enviar_correo

    url = construir_url_invitacion(request, usuario)
    enviado, error = enviar_correo(
        usuario.email,
        'Crea tu contraseña de Nexo ReV',
        'invitacion_paciente',
        {
            'paciente_nombre': paciente.nombre,
            'especialista_nombre': doctor.nombre,
            'enlace_invitacion': url,
            'vigencia_dias': INVITATION_TOKEN_MAX_AGE // (60 * 60 * 24),
        },
    )
    return enviado, error


def validar_nueva_contrasena(password, confirmation):
    if not isinstance(password, str) or not isinstance(confirmation, str):
        raise ValidationError('Completa los dos campos de contraseña.')
    if len(password) < 8:
        raise ValidationError('La contraseña debe tener al menos 8 caracteres.')
    if password != confirmation:
        raise ValidationError('Las contraseñas no coinciden.')
    return password

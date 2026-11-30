from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from .models import Usuario
from .validators import normalizar_telefono, validar_edad


AMBIGUOUS_EMAIL_ERROR = 'Hay más de un registro con ese correo. Contacta al administrador.'


def _one_email_match(queryset):
    matches = list(queryset.order_by('pk')[:2])
    if len(matches) > 1:
        raise ValidationError(AMBIGUOUS_EMAIL_ERROR)
    return matches[0] if matches else None


def actualizar_contacto(usuario, telefono=None, edad=None, paciente=None, validar=True):
    from princpal.models import Paciente

    if paciente is None and usuario.is_paciente:
        paciente = Paciente.objects.filter(usuario=usuario).first()

    role = usuario.role
    if validar:
        if telefono is not None:
            telefono = normalizar_telefono(telefono)
        if edad is not None:
            edad = validar_edad(edad, role)

    user_fields = []
    patient_fields = []
    if telefono is not None:
        usuario.telefono = telefono
        user_fields.append('telefono')
        if paciente:
            paciente.telefono = telefono
            patient_fields.append('telefono')
    if edad is not None:
        usuario.edad = edad
        user_fields.append('edad')
        if paciente:
            paciente.edad = edad
            patient_fields.append('edad')

    if user_fields:
        usuario.save(update_fields=user_fields)
    if paciente and patient_fields:
        paciente.save(update_fields=patient_fields)
    return paciente


def enlazar_paciente_con_usuario(usuario):
    from princpal.models import Paciente

    if not usuario.is_paciente:
        return None

    try:
        with transaction.atomic():
            paciente = Paciente.objects.select_for_update().filter(usuario=usuario).first()
            if paciente:
                return paciente

            paciente = _one_email_match(
                Paciente.objects.select_for_update().filter(email__iexact=usuario.email)
            )
            if paciente and paciente.usuario_id:
                raise ValidationError('Ya existe una cuenta con ese correo.')
            if paciente is None:
                paciente = Paciente.objects.create(
                    email=usuario.email,
                    nombre=usuario.nombre,
                    usuario=usuario,
                    doctor=None,
                    avance=0,
                    estado=Paciente.ESTADO_INICIAL,
                )
                if usuario.telefono or usuario.edad is not None:
                    actualizar_contacto(
                        usuario,
                        telefono=usuario.telefono or None,
                        edad=usuario.edad,
                        paciente=paciente,
                        validar=False,
                    )
                return paciente

            paciente.usuario = usuario
            paciente.save(update_fields=['usuario'])
            actualizar_contacto(
                usuario,
                telefono=paciente.telefono or usuario.telefono or None,
                edad=paciente.edad or usuario.edad,
                paciente=paciente,
                validar=False,
            )
            return paciente
    except IntegrityError as error:
        raise ValidationError('Ya existe una cuenta con ese correo.') from error


def crear_paciente_con_cuenta(doctor, nombre, email, telefono, edad, zona_afectada, request):
    from django.contrib.auth.hashers import make_password
    from princpal.models import Paciente

    from .invitations import enviar_invitacion_paciente
    from .validators import normalizar_correo, normalizar_telefono, validar_edad

    nombre = nombre.strip()
    zona_afectada = zona_afectada.strip()
    if len(nombre) < 3:
        raise ValidationError('Ingresa el nombre completo del paciente.')
    if not zona_afectada:
        raise ValidationError('Ingresa la zona afectada del paciente.')

    email = normalizar_correo(email)
    telefono = normalizar_telefono(telefono)
    edad = validar_edad(edad, Usuario.ROLE_PACIENTE)

    try:
        with transaction.atomic():
            usuario_existente = _one_email_match(
                Usuario.objects.select_for_update().filter(email__iexact=email)
            )
            paciente = _one_email_match(
                Paciente.objects.select_for_update().filter(email__iexact=email)
            )

            if usuario_existente:
                if usuario_existente.role == Usuario.ROLE_DOCTOR:
                    raise ValidationError('Ese correo pertenece a una cuenta de especialista.')
                if not paciente:
                    raise ValidationError('Ese paciente ya tiene cuenta, pero no tiene expediente. Contacta al administrador.')
                if paciente and paciente.doctor_id == doctor.pk:
                    raise ValidationError('Ese paciente ya está en tu lista.')
                if paciente and paciente.doctor_id:
                    raise ValidationError('Ese paciente ya está asignado a otro especialista.')
                raise ValidationError('Ese paciente ya tiene cuenta. Selecciónalo en «Asignar paciente registrado».')

            if paciente and paciente.doctor_id not in (None, doctor.pk):
                raise ValidationError('Ese paciente ya está asignado a otro especialista.')
            if paciente and paciente.usuario_id:
                raise ValidationError('Ya existe una cuenta con ese correo.')

            nombre_paciente = paciente.nombre if paciente and paciente.nombre.strip() else nombre
            telefono_paciente = paciente.telefono if paciente and paciente.telefono else telefono
            edad_paciente = paciente.edad if paciente and paciente.edad else edad
            zona_paciente = paciente.zona_afectada if paciente and paciente.zona_afectada else zona_afectada

            usuario = Usuario(
                email=email,
                nombre=nombre_paciente,
                role=Usuario.ROLE_PACIENTE,
                is_active=True,
                password=make_password(None),
            )
            usuario.save()

            created = paciente is None
            if created:
                paciente = Paciente(
                    email=email,
                    nombre=nombre_paciente,
                    doctor=doctor,
                    usuario=usuario,
                    avance=0,
                    estado=Paciente.ESTADO_INICIAL,
                    zona_afectada=zona_paciente,
                )
                paciente.save()
            else:
                paciente.email = email
                paciente.nombre = nombre_paciente
                paciente.doctor = paciente.doctor or doctor
                paciente.usuario = usuario
                paciente.zona_afectada = zona_paciente
                paciente.save(update_fields=[
                    'email',
                    'nombre',
                    'doctor',
                    'usuario',
                    'zona_afectada',
                ])

            actualizar_contacto(
                usuario,
                telefono=telefono_paciente,
                edad=edad_paciente,
                paciente=paciente,
            )
    except IntegrityError as error:
        raise ValidationError('Ya existe una cuenta con ese correo.') from error

    invitation_sent, invitation_error = enviar_invitacion_paciente(
        request,
        usuario,
        paciente,
        doctor,
    )
    return paciente, created, invitation_sent, invitation_error

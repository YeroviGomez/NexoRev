from django.contrib import messages
from django.contrib.auth.hashers import is_password_usable
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_http_methods

from .invitations import obtener_usuario_invitacion, validar_nueva_contrasena
from .models import Usuario
from .services import AMBIGUOUS_EMAIL_ERROR, actualizar_contacto, enlazar_paciente_con_usuario
from .validators import normalizar_correo, normalizar_telefono, validar_edad


def _register_user(request, role):
    context = {'role': role}

    if request.method == 'POST':
        nombre = request.POST.get('fullName', '').strip()
        email = request.POST.get('email', '')
        telefono = request.POST.get('phone', '')
        edad = request.POST.get('age', '')
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirmPassword', '')
        especialidad = request.POST.get('specialty', '').strip()
        colegiado = request.POST.get('licenseNumber', '').strip()

        if len(nombre) < 3:
            context['error_message'] = 'Ingresa tu nombre completo.'
        elif len(password) < 8:
            context['error_message'] = 'La contraseña debe tener al menos 8 caracteres.'
        elif password != confirm_password:
            context['error_message'] = 'Las contraseñas no coinciden.'
        elif role == Usuario.ROLE_DOCTOR and (not especialidad or not colegiado):
            context['error_message'] = 'Completa la especialidad y el número de colegiado.'
        else:
            try:
                email = normalizar_correo(email)
                telefono = normalizar_telefono(telefono)
                edad = validar_edad(edad, role)
            except ValidationError as error:
                context['error_message'] = error.messages[0]
            else:
                try:
                    with transaction.atomic():
                        existing_users = list(
                            Usuario.objects.select_for_update()
                            .filter(email__iexact=email)
                            .order_by('pk')[:2]
                        )
                        if len(existing_users) > 1:
                            raise ValidationError(AMBIGUOUS_EMAIL_ERROR)
                        if existing_users:
                            existing_user = existing_users[0]
                            if (
                                existing_user.role == Usuario.ROLE_PACIENTE
                                and existing_user.is_active
                                and not is_password_usable(existing_user.password)
                            ):
                                raise ValidationError(
                                    'Tu especialista ya creó tu cuenta. Revisa tu correo para fijar tu contraseña o usa «Olvidé mi contraseña».'
                                )
                            raise ValidationError('Ya existe una cuenta con ese correo.')

                        if role == Usuario.ROLE_PACIENTE:
                            from princpal.models import Paciente

                            existing_patients = list(
                                Paciente.objects.select_for_update()
                                .filter(email__iexact=email)
                                .order_by('pk')[:2]
                            )
                            if len(existing_patients) > 1:
                                raise ValidationError(AMBIGUOUS_EMAIL_ERROR)
                            if existing_patients and existing_patients[0].usuario_id:
                                raise ValidationError('Ya existe una cuenta con ese correo.')

                        usuario = Usuario(
                            email=email,
                            nombre=nombre,
                            role=role,
                            especialidad=especialidad,
                            colegiado=colegiado,
                            modo_oscuro=False,
                        )
                        usuario.set_password(password)
                        usuario.save()

                        if role == Usuario.ROLE_PACIENTE:
                            paciente = enlazar_paciente_con_usuario(usuario)
                            if paciente.email != email:
                                paciente.email = email
                                paciente.save(update_fields=['email'])
                            actualizar_contacto(
                                usuario,
                                telefono=telefono,
                                edad=edad,
                                paciente=paciente,
                            )
                        else:
                            actualizar_contacto(usuario, telefono=telefono, edad=edad)
                except ValidationError as error:
                    context['error_message'] = error.messages[0]
                except IntegrityError:
                    context['error_message'] = 'Ya existe una cuenta con ese correo.'
                else:
                    return redirect('login')

    return render(request, 'crear_cuenta.html', context)


def crear_cuenta_view(request):
    return _register_user(request, Usuario.ROLE_PACIENTE)


def crear_cuenta_paciente_view(request):
    return _register_user(request, Usuario.ROLE_PACIENTE)


def crear_cuenta_doctor_view(request):
    return _register_user(request, Usuario.ROLE_DOCTOR)


@cache_control(no_store=True)
@require_http_methods(['GET', 'POST'])
def invitar_paciente_view(request, token):
    usuario = obtener_usuario_invitacion(token)
    if usuario is None:
        return render(
            request,
            'invitacion_paciente.html',
            {
                'error_message': (
                    'El enlace no es válido, venció o ya fue usado. '
                    'Usa «Olvidé mi contraseña» o pide a tu especialista que reenvíe la invitación.'
                ),
                'invitation_invalid': True,
            },
            status=410,
        )

    from princpal.models import Paciente

    paciente = Paciente.objects.filter(usuario=usuario).first()
    paciente_nombre = paciente.nombre if paciente else usuario.nombre

    if request.method == 'POST':
        try:
            password = validar_nueva_contrasena(
                request.POST.get('newPassword'),
                request.POST.get('confirmPassword'),
            )
        except ValidationError as error:
            return render(
                request,
                'invitacion_paciente.html',
                {
                    'error_message': error.messages[0],
                    'invitation_token': token,
                    'paciente_nombre': paciente_nombre,
                },
                status=400,
            )

        try:
            with transaction.atomic():
                locked_user = Usuario.objects.select_for_update().filter(
                    pk=usuario.pk,
                    role=Usuario.ROLE_PACIENTE,
                    is_active=True,
                ).first()
                if not locked_user or obtener_usuario_invitacion(token) is None:
                    return render(
                        request,
                        'invitacion_paciente.html',
                        {
                            'error_message': (
                                'El enlace no es válido, venció o ya fue usado. '
                                'Usa «Olvidé mi contraseña» o pide a tu especialista que reenvíe la invitación.'
                            ),
                            'invitation_invalid': True,
                            'paciente_nombre': paciente_nombre,
                        },
                        status=410,
                    )

                locked_user.set_password(password)
                locked_user.save(update_fields=['password'])
        except IntegrityError:
            return HttpResponse(
                'No se pudo guardar la contraseña. Intenta nuevamente.',
                status=500,
            )

        messages.success(request, 'Tu contraseña quedó creada. Ya puedes iniciar sesión.')
        return redirect('login')

    return render(
        request,
        'invitacion_paciente.html',
        {
            'invitation_token': token,
            'paciente_nombre': paciente_nombre,
        },
    )

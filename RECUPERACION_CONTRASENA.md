# Recuperación de contraseña

## Resumen

NexoRev implementa una recuperación en varias etapas:

1. solicitud del correo;
2. código de recuperación enviado por correo;
3. respuestas a las preguntas de seguridad, si la cuenta las configuró;
4. ingreso y confirmación de una contraseña nueva.

El código temporal, el correo y los estados de verificación se conservan en la sesión. Los modelos `PasswordRecovery`, `TwoFactorCode` y `RecoverySecurityAttempt` forman parte de la estructura migrada de la aplicación.

## Rutas

| Acción | Ruta |
|---|---|
| Solicitar recuperación | `/login/recuperar_contraseña/` |
| Verificar código y continuar | `/login/verify-recovery-code/` |
| Inicio de sesión | `/login/` |

El enlace “¿Olvidaste tu contraseña?” se encuentra en la página de inicio de sesión.

## Flujo

### 1. Solicitud

La vista normaliza el correo a minúsculas y valida su formato y dominio. Los dominios permitidos son `gmail.com`, `hotmail.com`, `outlook.com`, `live.com`, `yahoo.com`, `icloud.com`, `protonmail.com`, `zoho.com`, `aol.com`, `gmx.com`, `yandex.com`, `mail.com`, `fastmail.com` y `tutanota.com`.

Si el correo no existe o la cuenta está inactiva, la respuesta no revela si está registrado. Si existe, se genera un código aleatorio de seis dígitos y se envía por correo.

### 2. Código

El código vence a los 15 minutos y debe ingresar exactamente seis dígitos. No se usa el modelo `PasswordRecovery` para validar el código actual: la vista compara el código generado contra el almacenado en la sesión.

### 3. Preguntas de seguridad

Las cuentas que hayan configurado al menos una pregunta deben responder todas las preguntas asociadas. Las respuestas se normalizan eliminando espacios excesivos y convirtiéndolas a minúsculas. Se comparan contra el hash generado por Django; las respuestas claras no se guardan ni se incluyen en las respuestas de la API.

Las cuentas sin preguntas continúan directamente al cambio de contraseña.

Si las preguntas cambian mientras una recuperación está pendiente, el proceso se reinicia y solicita un nuevo código.

### 4. Nueva contraseña

La contraseña nueva debe cumplir:

- al menos ocho caracteres;
- contener letras y números;
- ser confirmada igual en ambos campos.

La contraseña se guarda con `set_password()`, que aplica el hash de Django.

## Límites de intentos

Los intentos fallidos se registran en `RecoverySecurityAttempt`. La solicitud y la verificación pueden bloquearse después de cinco fallos en una ventana de 15 minutos, contabilizados por correo. Durante el bloqueo no se envía un nuevo código.

Los intentos incluyen:

- código de correo incorrecto;
- una o varias respuestas de seguridad incorrectas.

El registro guarda correo, dirección IP y fecha, pero no almacena el código ni las respuestas.

## Configuración del correo

Si no existen `EMAIL_HOST_USER` y `EMAIL_HOST_PASSWORD`, Django usa el backend de consola y muestra los correos en la terminal.

Para usar SMTP:

```powershell
$env:EMAIL_HOST = 'smtp.gmail.com'
$env:EMAIL_PORT = '587'
$env:EMAIL_USE_TLS = 'true'
$env:EMAIL_HOST_USER = 'tu-correo@gmail.com'
$env:EMAIL_HOST_PASSWORD = 'tu-contraseña-de-aplicacion'
$env:DEFAULT_FROM_EMAIL = 'tu-correo@gmail.com'
```

Para Gmail se debe usar una contraseña de aplicación y no la contraseña normal de la cuenta. Las credenciales deben configurarse como variables de entorno y no agregarse al código, a la documentación ni al repositorio.

Consulta `README.md` para las instrucciones permanentes de Windows con `setx`.

## Modelos relacionados

- `Usuario.security_questions`: preguntas configuradas por el usuario.
- `PasswordRecovery`: registros históricos de recuperación.
- `RecoverySecurityAttempt`: intentos fallidos y bloqueo.
- `TwoFactorCode`: códigos de inicio de sesión en dos pasos.

La recuperación no elimina ni reemplaza los registros existentes de otros usuarios.

## Pruebas

Las pruebas automatizadas del flujo están en `login/tests.py`:

```powershell
python manage.py test login.tests.PasswordRecoverySecurityTests
```

También se puede ejecutar el módulo completo:

```powershell
python manage.py test login
```

`test_password_recovery.py` contiene un script auxiliar y no sustituye el conjunto formal de pruebas de Django.

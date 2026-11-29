# Conectar Django con PostgreSQL

NexoRev utiliza PostgreSQL como motor de datos. Django crea las tablas mediante migraciones; no debes crear manualmente las tablas de la aplicación.

## Requisitos

- PostgreSQL instalado y en ejecución.
- Python y las dependencias de `requirements.txt`.
- Acceso a `psql` o pgAdmin.

## Crear la base de datos

Ejecuta las siguientes sentencias como un usuario administrador de PostgreSQL, por ejemplo `postgres`. Sustituye las contraseñas por valores propios; no reutilices credenciales de ejemplo en un entorno compartido.

```sql
CREATE DATABASE nexorev_db;
CREATE USER nexorev_admin WITH PASSWORD 'CAMBIA_ESTA_CONTRASENA';
ALTER DATABASE nexorev_db OWNER TO nexorev_admin;
GRANT ALL PRIVILEGES ON DATABASE nexorev_db TO nexorev_admin;
```

Conéctate a `nexorev_db` y concede los permisos necesarios sobre el esquema:

```sql
\c nexorev_db
GRANT USAGE, CREATE ON SCHEMA public TO nexorev_admin;
ALTER SCHEMA public OWNER TO nexorev_admin;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO nexorev_admin;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO nexorev_admin;
```

Los permisos del esquema deben otorgarse después de que el usuario sea dueño de la base de datos o después de crear el esquema.

## Valores predeterminados de la aplicación

`NexoRev/settings.py` lee estas variables:

| Variable | Valor predeterminado |
|---|---|
| `POSTGRES_DB` | `nexorev_db` |
| `POSTGRES_USER` | `nexorev_admin` |
| `POSTGRES_PASSWORD` | Contraseña configurada en PostgreSQL |
| `POSTGRES_HOST` | `localhost` |
| `POSTGRES_PORT` | `5436` |

La contraseña predeterminada aparece únicamente como valor de desarrollo. Cámbiala en PostgreSQL y configúrala mediante variables de entorno.

## Configurar variables en PowerShell

Desde la sesión actual:

```powershell
$env:POSTGRES_DB = 'nexorev_db'
$env:POSTGRES_USER = 'nexorev_admin'
$env:POSTGRES_PASSWORD = 'CAMBIA_ESTA_CONTRASENA'
$env:POSTGRES_HOST = 'localhost'
$env:POSTGRES_PORT = '5436'
```

Para conservarlas en el usuario de Windows:

```powershell
setx POSTGRES_DB "nexorev_db"
setx POSTGRES_USER "nexorev_admin"
setx POSTGRES_PASSWORD "CAMBIA_ESTA_CONTRASENA"
setx POSTGRES_HOST "localhost"
setx POSTGRES_PORT "5436"
```

Después de `setx`, abre nuevamente VS Code y todas las terminales. Si PostgreSQL usa el puerto estándar `5432`, configura `POSTGRES_PORT=5432`.

## Instalar dependencias y aplicar migraciones

Desde la raíz del proyecto:

```powershell
python -m pip install -r requirements.txt
python manage.py makemigrations
python manage.py migrate
```

Usa `makemigrations` para detectar cambios en los modelos. Para una instalación nueva, `migrate` crea todas las tablas necesarias, incluyendo usuarios, recuperación, 2FA, pacientes, mensajes y notificaciones.

## Crear un usuario

No insertes contraseñas en texto claro ni use SQL para administrarlas manualmente. Para crear una cuenta desde Django:

```powershell
python manage.py shell
```

```python
from crear_cuenta.models import Usuario

usuario = Usuario(email='usuario@dominio.com', nombre='Usuario de prueba')
usuario.set_password('UnaClaveSegura123')
usuario.save()
```

El campo `password` almacena un hash generado por Django y no una contraseña legible.

## Verificar y ejecutar

```powershell
python manage.py check
python manage.py runserver
```

Si falla la conexión, verifica:

- que PostgreSQL esté iniciado;
- que el puerto coincide con `POSTGRES_PORT`;
- que el usuario y la contraseña sean válidos;
- que `nexorev_db` exista;
- que el usuario tenga permisos sobre el esquema `public`;
- que el firewall o el servidor permitan la conexión.

Pruebas con la base configurada:

```powershell
python manage.py test login crear_cuenta princpal notificaciones mensajeria ajustes
```

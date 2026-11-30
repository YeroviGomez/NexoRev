# NexoRev
Aplicación orientada a fisioterapia

## Requisitos

- Windows con PowerShell.
- Python compatible con las dependencias declaradas en `requirements.txt`.
- PostgreSQL.
- FFmpeg opcional para generar variantes HLS de los videos.
- Redis opcional para desplegar Channels con el backend `redis`.

## Instalación

Desde PowerShell:

```powershell
git clone <URL_DEL_REPOSITORIO>
cd NexoRev
python -m venv env
.\env\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py check
python manage.py runserver
```

La ruta de trabajo puede variar según la ubicación del repositorio. Para entrar al entorno incluido en la ruta de desarrollo existente, activa `..\Scripts\Activate.ps1` desde la carpeta del proyecto o ejecuta `python -m pip`.

## PostgreSQL

La aplicación usa PostgreSQL por defecto. Los valores configurables son:

- `POSTGRES_DB`: base de datos, predeterminada `nexorev_db`.
- `POSTGRES_USER`: usuario, predeterminado `nexorev_admin`.
- `POSTGRES_PASSWORD`: contraseña del usuario.
- `POSTGRES_HOST`: servidor, predeterminado `localhost`.
- `POSTGRES_PORT`: puerto, predeterminado `5436`.

La contraseña predeterminada del desarrollo no debe conservarse ni compartirse en producción. Consulta `POSTGRESQL_SETUP.md` para crear la base, el usuario y aplicar las migraciones.

## Variables de correo

- `EMAIL_HOST`
- `EMAIL_PORT`
- `EMAIL_USE_TLS`
- `EMAIL_HOST_USER`
- `EMAIL_HOST_PASSWORD`
- `DEFAULT_FROM_EMAIL`
- `EMAIL_BACKEND` (opcional)

Sin usuario y contraseña SMTP, Django usa el backend de consola. Esto permite desarrollar y revisar 2FA y recuperación sin enviar mensajes externos.

## Configuración del correo

En desarrollo, si no se configuran credenciales de correo, Django usa el
backend de consola: el código 2FA y el aviso de inicio de sesión se muestran
como correos en la terminal donde se ejecuta el servidor. El aviso se envía
únicamente después de completar correctamente la verificación 2FA.

Para enviar correos reales por Gmail, usa una contraseña de aplicación y define
estas variables en PowerShell antes de iniciar Django. Al detectar ambas
credenciales, Django usa SMTP automáticamente:

```powershell
$env:EMAIL_HOST_USER = 'tu-correo@gmail.com'
$env:EMAIL_HOST_PASSWORD = 'tu-contraseña-de-aplicacion'
$env:DEFAULT_FROM_EMAIL = $env:EMAIL_HOST_USER
```

No uses la contraseña normal de Gmail ni guardes estas variables en el código.

## Funcionalidades incorporadas

### Roles de paciente y médico

La aplicación diferencia entre cuentas de paciente y médico. Cada rol recibe
una experiencia adaptada y el acceso se protege mediante middleware.

### Inicio médico y Dashboard analítico

El Inicio del médico reúne el resumen de la consulta, las acciones rápidas,
solicitudes pendientes, sesiones programadas, retroalimentación reciente de
rutinas y pacientes asignados. Desde sus modales se pueden agendar sesiones,
asignar rutinas, registrar evaluaciones y añadir pacientes. El expediente de
cada paciente ofrece sus datos clínicos y permite definir objetivos con el
paciente ya seleccionado.

El Dashboard es de análisis y solo lectura: muestra métricas de pacientes
activos, avance promedio, dolor EVA y cumplimiento de objetivos, además de
gráficas de evolución del dolor, objetivos, asistencia a sesiones, progreso
por paciente y valores clínicos frente a sus metas. Sus filtros permiten
seleccionar paciente, fechas y estado del tratamiento; las gráficas se
actualizan automáticamente cada minuto. El Calendario también permite agendar
una sesión para el día seleccionado.

Las métricas clínicas viven en el catálogo global `Metrica`, con nombre,
unidad, dirección de mejora y límites opcionales. Los médicos activos pueden
añadir métricas; los nombres no se duplican al cambiar mayúsculas/minúsculas.
El catálogo incluye una única métrica EVA, creada automáticamente cuando se
guarda una evaluación, y cada evaluación puede guardar varias `MedicionClinica`.
Los objetivos `ObjetivoTerapeutico` se enlazan a una métrica del catálogo y
mantienen su criterio propio: alcanzar/superar la meta o reducir hasta ese
valor. El cumplimiento usa la última medición de esa métrica por fecha de
evaluación y PK, comparando valores decimales. Los campos de texto antiguos de
métrica/unidad se conservan temporalmente, pero la aplicación ya no los escribe.
Las evaluaciones, objetivos, sesiones y asignaciones siguen limitados a
pacientes del médico asignado mediante `doctor_id`.

Los datos antiguos de dolor disponibles en el diagnóstico del paciente se
utilizan como punto histórico cuando aún no hay evaluaciones clínicas nuevas.
Los objetivos usan la métrica y unidad del catálogo; EVA también puede ser una
meta terapéutica. Cada sesión puede asociarse a un objetivo o programarse como
sesión general.

### Plantillas, asignaciones y seguimiento de rutinas

Las plantillas reúnen videos y ejercicios reutilizables; cada asignación
vincula una plantilla con un paciente, fechas de inicio y fin, y días de la
semana. El formulario muestra los días como opciones accesibles, ofrece
frecuencias rápidas y calcula las ocurrencias antes de guardar. Los registros
anteriores con una fecha única se conservan como asignaciones de un solo día.

La dosis se copia a los ejercicios asignados —series, repeticiones, duración y
notas del médico— por lo que cambiar una plantilla no altera las indicaciones
de asignaciones existentes. Las ocurrencias se generan según el calendario
seleccionado. El paciente puede consultar sus ejercicios por fecha y marcar
cada ocurrencia como completada, registrando dolor EVA de 0 a 10, dificultad y
un comentario opcional. El médico consulta las cinco respuestas más recientes
en Inicio y el historial completo en Rutinas y en el expediente del paciente.

### Sesiones y solicitudes de reagendamiento

Las sesiones incluyen estado (programada, completada, cancelada o no asistió),
duración, enlace de videollamada o ubicación y un objetivo terapéutico opcional
del paciente; sin objetivo se registra como “Sesión general”. El calendario distingue los estados; una solicitud
pendiente se muestra a partir del historial de `SolicitudReagendamiento`, sin
convertirla en un estado almacenado de la sesión.

Se comprueba el solapamiento de horarios de médico y paciente al agendar,
reagendar, aprobar una solicitud o aceptar una alternativa. Las solicitudes
conservan su historial y el horario efectivo aprobado es el que se usa para
calendario, dashboard y métricas.

### Expediente médico del paciente

El expediente, disponible desde la tarjeta del paciente, organiza
Evaluaciones, Objetivos, Rutinas y Sesiones en pestañas. Muestra la evolución
clínica, dosis, ocurrencias, retroalimentación y citas; desde la pestaña de
Sesiones se pueden revisar solicitudes pendientes con el flujo ya existente.
Al iniciar una acción desde el expediente, el dashboard fija el paciente en
los formularios existentes. Se puede salir de ese contexto para recuperar el
dashboard general. Las consultas y operaciones del expediente se limitan a los
pacientes asignados al médico.

### Validaciones clínicas, métricas y fechas

El dolor EVA se valida entre 0 y 10 tanto en cliente como en servidor. La
gráfica del expediente muestra el historial EVA individual. La asistencia se
calcula como sesiones atendidas sobre sesiones cuya fecha vigente ya se
cumplió; excluye sesiones futuras y canceladas, e incluye las no asistidas en
el denominador. La adherencia a rutinas compara las ocurrencias completadas
con las programadas hasta hoy. Los reagendamientos aprobados se calculan con
la fecha nueva, no con la fecha original.

Las fechas presentadas en la interfaz siguen el formato `dd/mm/aaaa` (con hora
cuando corresponde); los valores de fecha y hora transmitidos y almacenados
mantienen sus formatos de datos originales.

### Preguntas de seguridad

Desde **Perfil → Seguridad de la cuenta**, cada usuario puede configurar al
menos dos preguntas predefinidas o personalizadas. Las respuestas se normalizan
y almacenan con hash; no se muestran en la interfaz ni se incluyen en las
respuestas de la API. Para las cuentas que tengan preguntas configuradas, la
recuperación de contraseña requiere verificar el código enviado por correo y
responder correctamente todas las preguntas. Los errores de código o de
respuesta se registran sin almacenar las respuestas y limitan la recuperación
a cinco intentos por correo en una ventana de 15 minutos. Las cuentas sin
preguntas conservan la recuperación por código para no bloquear a usuarios
existentes.

### Mi Progreso del paciente

La vista del paciente reúne la etapa del tratamiento, historial gráfico,
objetivos que cumplen las evaluaciones clínicas, sesiones y rutinas
programadas. El porcentaje general es el promedio de cuatro porcentajes:
objetivos cumplidos, asistencia a sesiones cuya fecha vigente ya se cumplió
(sesiones atendidas sobre programadas; excluye canceladas y futuras), rutinas
programadas hasta hoy que se completaron y evaluaciones con reducción del dolor
frente a la evaluación anterior. Un componente sin registros aporta 0 %.

El fisioterapeuta asigna rutinas de ejercicios a sus pacientes desde el
dashboard, con fechas y días de frecuencia. Al marcarse una ocurrencia como
completada se guarda su retroalimentación; se conserva el historial de avances
en el paciente.
La vista consulta los datos actuales y los refresca periódicamente, incluso
cuando se registran sesiones o evaluaciones desde otra sesión.

### Expediente del paciente

Al seleccionar una tarjeta, el médico consulta el expediente dentro del
apartado **Diagnóstico**, con datos, progreso, gráfica, historial de avance y
sesiones. El formulario de diagnóstico no se muestra a médicos.

### Filtros y ordenamiento

El dashboard permite mostrar únicamente pacientes de una etapa: Inicial
(0–30 %), En proceso (31–70 %), Avanzado (71–99 %) o Finalizado (100 %).
También permite ordenar por progreso, edad o nombre, de mayor a menor o de
menor a mayor. La opción **Todos** muestra nuevamente la lista completa.

### Progreso y estados visuales

El modelo `Paciente` recalcula automáticamente el estado según el avance y
conserva el historial de cambios. Los estados utilizan colores rojo, naranja,
amarillo y verde intenso.

### Mejoras de modo oscuro

Se ampliaron los estilos del modo oscuro para paneles, tarjetas, formularios,
selectores, botones, expedientes y estados, manteniendo contraste y legibilidad.

## Conexión a PostgreSQL

Para conectar la aplicación a PostgreSQL, consulta `POSTGRESQL_SETUP.md`.

## Funcionalidad videos

La aplicación permite reproducir videos locales de rehabilitación y videos
externos de YouTube desde la vista de detalle. Los videos locales utilizan un
reproductor basado en Plyr con controles de reproducción, pausa, avance,
volumen, velocidad, pantalla completa y configuración de calidad. El video se
carga con metadatos iniciales para evitar descargarlo completo antes de tiempo.

### Generación y reproducción de calidades

Cuando FFmpeg está instalado y disponible, cada video local se procesa en tres
variantes: `360p`, `480p` y `720p`. También se genera un manifiesto HLS maestro
(`master.m3u8`) compuesto por segmentos de aproximadamente seis segundos.
HLS.js carga el manifiesto en los navegadores que no reproducen HLS de forma
nativa y, en navegadores compatibles como Safari, se utiliza el soporte nativo.
Si HLS falla de forma irrecuperable, el reproductor vuelve al archivo MP4
original.

### Cambio manual de calidad

Desde **Configuración > Calidad**, la persona puede elegir `360p`, `480p` o
`720p`. El reproductor cambia la fuente correspondiente y conserva, cuando es
posible, el punto exacto de reproducción y el estado de pausa o reproducción.
El indicador sobre el reproductor muestra la calidad activa.

### Calidad automática

La opción **Automática** utiliza la fuente HLS maestra cuando el video sigue el
flujo HLS. En ese flujo, HLS.js puede escoger entre `360p`, `480p` y `720p`
según el ancho de banda y las condiciones de reproducción, reduciendo la
calidad si la conexión no permite una reproducción fluida y aumentándola cuando
mejora.

Si el video se sirve mediante fuentes MP4 derivadas, el reproductor inicia en
`720p` y permite cambiar manualmente entre ellas; `Automática` vuelve al
archivo original. Cuando no es posible generar HLS, se mantiene el MP4 original
como respaldo y no se ofrecen variantes adaptativas.

En Windows, instala FFmpeg y confirma que el siguiente comando funcione en
PowerShell antes de iniciar Django:

```powershell
ffmpeg -version
```

Después aplica la migración:

```powershell
python manage.py migrate
```

Los videos cargados antes de instalar FFmpeg seguirán usando el MP4 original;
para convertirlos a HLS hay que volver a cargarlos o ejecutar una tarea de
conversión para los registros existentes.

Para configurar o reparar PostgreSQL, usa la guía versionada
`POSTGRESQL_SETUP.md`. No sustituyas las migraciones de Django con tablas SQL
manuales ni reutilices credenciales heredadas.

Las instrucciones SQL manuales heredadas se eliminaron de esta sección porque
Django debe crear y modificar el esquema mediante migraciones.

-

## Ejecución local con tareas de notificación

Desde la carpeta `env\NexoRev`, inicia el servidor local y las tareas
periódicas con:

```powershell
python manage.py run_local
```

Si el entorno virtual no está activado, puedes invocar directamente su Python:

```powershell
..\Scripts\python.exe manage.py run_local
```

Usa `run_local` en lugar de `runserver` cuando quieras que se ejecuten también
las tareas automáticas; no inicies ambos comandos al mismo tiempo. `run_local`
inicia el mismo servidor local, pero sin el recargador automático. También
ejecuta los recordatorios y los reintentos de alertas cada cinco minutos, y los
resúmenes semanales cada hora.
Las tareas se revisan al iniciar y luego según su frecuencia. Para usar otro
puerto, pasa la dirección como en `runserver`, por ejemplo:
`python manage.py run_local 127.0.0.1:8001`.

Mantén abierta la terminal y la computadora encendida. `Ctrl+C` detiene tanto
el servidor como las tareas; esta opción no inicia Nexo automáticamente después
de reiniciar Windows y está destinada al desarrollo local.

Como alternativa, si se ejecuta el servidor sin `run_local` o se despliega en
un servidor, programa los comandos de gestión con el planificador del sistema
operativo o del proveedor de hosting.

### Comandos y frecuencias

- `python manage.py reintentar_alertas_pendientes` — cada 5 minutos. Reintenta
  los correos de alertas de dolor pendientes. Acepta `--dry-run` y
  `--ahora "AAAA-MM-DD HH:MM"` para simular la fecha/hora de corte.
- `python manage.py enviar_recordatorios` — cada 5 minutos. Envía los
  recordatorios de rutinas pendientes según la hora local del paciente. Acepta
  `--dry-run` y `--ahora "AAAA-MM-DD HH:MM"` como referencia UTC.
- `python manage.py enviar_resumenes_semanales` — cada hora. Envía el resumen de
  la semana anterior completa cuando ya pasó el horario configurado en la zona
  del paciente. Acepta `--dry-run` y `--ahora` en UTC; puede indicarse sin sufijo,
  con `Z` o con `+00:00`, y se rechazan otros desfases. Por ejemplo, el domingo
  8 de marzo de 2026 a las 20:00 en El Salvador (UTC-6) equivale al lunes 9 a las
  02:00 UTC:

  ```powershell
  python manage.py enviar_resumenes_semanales --ahora "2026-03-09 02:00"
  ```

## Configuración segura del correo SMTP

Las credenciales de Gmail no se guardan en el código ni se deben subir a GitHub.
Configúralas como variables permanentes del usuario en Windows.

1. Activa la verificación en dos pasos de la cuenta de Google.
2. Genera una **contraseña de aplicación** desde **Cuenta de Google > Seguridad > Contraseñas de aplicaciones**.
3. Abre PowerShell y reemplaza los marcadores por tus datos reales:

```powershell
setx EMAIL_HOST_USER "******"
setx EMAIL_HOST_PASSWORD "******"
setx DEFAULT_FROM_EMAIL "******"
setx EMAIL_HOST "smtp.gmail.com"
setx EMAIL_PORT "587"
setx EMAIL_USE_TLS "true"
```

No uses la contraseña normal de Gmail. Usa únicamente la contraseña de aplicación.

4. Cierra y vuelve a abrir VS Code, las terminales y los procesos de Django para cargar las variables.
5. Verifica únicamente que existen sin mostrar sus valores:

```powershell
[Environment]::GetEnvironmentVariable("EMAIL_HOST_USER", "User") -ne $null
[Environment]::GetEnvironmentVariable("EMAIL_HOST_PASSWORD", "User") -ne $null
```

Para cambiar una credencial, ejecuta nuevamente `setx` con el nuevo valor.

Para eliminar todas las variables configuradas:

```powershell
[Environment]::SetEnvironmentVariable("EMAIL_HOST_USER", $null, "User")
[Environment]::SetEnvironmentVariable("EMAIL_HOST_PASSWORD", $null, "User")
[Environment]::SetEnvironmentVariable("DEFAULT_FROM_EMAIL", $null, "User")
[Environment]::SetEnvironmentVariable("EMAIL_HOST", $null, "User")
[Environment]::SetEnvironmentVariable("EMAIL_PORT", $null, "User")
[Environment]::SetEnvironmentVariable("EMAIL_USE_TLS", $null, "User")
```
 

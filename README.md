# Pehuajó Reporta

Plataforma web para reportar problemas en la vía pública de Pehuajó mediante un mapa, con gestión privada de los reportes por parte del equipo.

## MVP acordado

- Carga pública de reportes sin necesidad de crear una cuenta.
- Solicitar al menos un dato de contacto: nombre o email.
- Consultar los reportes en un mapa público.
- Mostrar públicamente ubicación, categoría y estado; mantener descripción, fotos y datos de contacto privados para el equipo.
- Publicar un reporte en el mapa solo después de que el equipo lo apruebe.
- Gestionar y revisar los reportes desde el panel privado de Django.
- Usar los estados recibido, en curso y resuelto.
- Enviar confirmación y cambios de estado por email cuando se informe una dirección.
- Permitir inicio y registro con Google mediante OAuth cuando se configuren las credenciales.

## Tecnologías

- Python 3.12 (probado localmente).
- Django 5.2.
- SQLite para desarrollo local; PostgreSQL se configura mediante `DATABASE_URL` para un entorno online.

El mapa usa Leaflet y los mosaicos de OpenStreetMap; para cargar el mapa hace falta conexión a internet. La búsqueda de direcciones y calles consulta Nominatim de OpenStreetMap. Para buscar una esquina (por ejemplo, `Alem y Alfonsín`, `Alem esq. Alfonsín` o `Alem & Alfonsín`), se consultan las geometrías de ambas calles y se calcula su cruce. Al marcar o mover un punto en el mapa, también se consulta su dirección aproximada para mostrarla en el formulario, incluyendo altura y localidad si esos datos están disponibles; no todos los puntos tienen una altura identificable. Las búsquedas se cachean y se espacian para respetar el uso del servicio; las direcciones y coordenadas se envían a OpenStreetMap. Antes de publicar el servicio, revisar las políticas y atribuciones de mapas y geocodificación.

Las páginas públicas heredan su estructura compartida desde `reports/templates/reports/base.html`. La dirección aproximada seleccionada queda guardada con el reporte y se muestra al pasar el cursor sobre un marcador del mapa. Los reportes anteriores que no tengan dirección guardada la consultan al pasar el cursor; esa consulta usa la caché y los límites de Nominatim.

## Preparar el entorno local

Desde la raíz del repositorio:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

La página de inicio queda disponible en <http://127.0.0.1:8000/>, el formulario para enviar un reporte en <http://127.0.0.1:8000/reportar/>, el mapa público en <http://127.0.0.1:8000/mapa/> y el panel administrativo en <http://127.0.0.1:8000/admin/>.

La configuración local usa SQLite, `DEBUG` activado y, por defecto, un backend de email que imprime los mensajes en la terminal. Si no definís `DJANGO_SECRET_KEY`, Django crea una clave local persistente en `.django_secret_key` (excluida de Git) para que las sesiones sigan siendo válidas al reiniciar el servidor. No borres ese archivo si querés conservar las sesiones activas. Al registrarte, recibís un enlace para activar la cuenta y confirmar tu email; vence en 48 horas. Los reportes enviados sin iniciar sesión siguen requiriendo confirmación por correo. Los reportes de cuentas activas usan el email ya confirmado del perfil y no vuelven a pedir confirmación. Cuando el equipo cambia el estado operativo del reporte (recibido, en curso o resuelto), se envía un aviso al email confirmado.

Para probar el envío real con Gmail, copiá `.env.example` como `.env` y completá `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD` y `DJANGO_DEFAULT_FROM_EMAIL` con tu dirección y contraseña de aplicación. La cuenta de Google necesita tener activada la verificación en dos pasos para crear una contraseña de aplicación; usá esa clave de 16 caracteres, no la contraseña habitual de Gmail. Configurá también `DJANGO_REPORT_NOTIFICATION_EMAILS` con una o más direcciones del equipo separadas por coma. El `.env` está excluido de Git: nunca compartas ni subas ese archivo. Reiniciá el servidor después de guardarlo. Si no llegan los correos, revisá también Spam y la terminal del servidor. El equipo recibe un aviso cuando el reporte ya puede revisarse: inmediatamente para cuentas verificadas y reportes sin email, o después de que una persona anónima confirme su dirección.

Para un entorno online, Django puede usar PostgreSQL mediante la variable `DATABASE_URL`; si no se define, sigue usando el archivo SQLite local `db.sqlite3`. La URL de la base debe guardarse como variable secreta del proveedor de hosting, no en el repositorio ni en `.env.example`. Antes de lanzar el sitio, crear la base PostgreSQL y ejecutar `python manage.py migrate` en el entorno online. Los reportes de SQLite local no se copian automáticamente: decidir y realizar cualquier migración de datos por separado, con una copia de seguridad y revisando primero si se quieren conservar los datos de prueba. En producción también definir `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False` y `DJANGO_ALLOWED_HOSTS`; no reutilizar la configuración de desarrollo.

El acceso se hace desde **Ingresar** y cualquier persona puede crear su cuenta desde **Registrate**. El email debe confirmarse antes de iniciar sesión. Las cuentas comunes acceden a las opciones públicas; el equipo sigue creando las cuentas con permiso de staff desde el panel de Django. Al iniciar sesión, la página de inicio saluda a la persona y ofrece **Mis reportes**, donde cada cuenta ve únicamente los reportes que envió estando autenticada. La sesión se renueva con la actividad y vence luego de 30 minutos sin actividad; también se puede cerrar manualmente desde **Cerrar sesión**.

### Inicio y registro con Google

El inicio y registro con Google se habilitan cuando están configuradas las dos variables `GOOGLE_OAUTH_CLIENT_ID` y `GOOGLE_OAUTH_CLIENT_SECRET`. Para desarrollo, en Google Cloud Console configurá Google Auth Platform con audiencia **Usuarios externos** y estado **Prueba**; agregá como usuarios de prueba las cuentas de Google que vayan a iniciar sesión. Creá un cliente OAuth de tipo **Aplicación web** con el origen autorizado `http://127.0.0.1:8000` y la URI de redirección `http://127.0.0.1:8000/accounts/google/login/callback/`. No hace falta crear una clave de API para el login.

Guardá el ID y el secreto en el `.env` local, usando exactamente los nombres `GOOGLE_OAUTH_CLIENT_ID` y `GOOGLE_OAUTH_CLIENT_SECRET`, y reiniciá el servidor. El `.env` está excluido de Git: nunca compartas ni subas ese archivo. La cuenta de Google debe devolver un email verificado. El primer acceso puede crear una cuenta local; por seguridad, Google no vincula automáticamente una cuenta local existente solo porque coincida el email.

Las cuentas nuevas, tanto las creadas con Google como las registradas con email y contraseña, son cuentas comunes: no reciben permisos de administración ni necesitan relación con el equipo. En modo **Prueba**, Google solo deja entrar a las cuentas agregadas como usuarios de prueba. Cuando la integración OAuth se publique en producción, cualquier persona podrá registrarse con su cuenta de Google; el registro habitual con email y contraseña seguirá disponible y también se podrá enviar un reporte sin crear una cuenta. Los permisos de staff se asignan por separado desde el admin de Django.

Para producción, es recomendable que el proyecto de Google Cloud y sus credenciales queden bajo una cuenta institucional administrada por el municipio, idealmente en un proyecto separado del de desarrollo. Configurá el dominio definitivo, el origen HTTPS y el callback `https://tu-dominio/accounts/google/login/callback/`; guardá las credenciales como secretos del hosting y completá el paso de publicación/verificación que Google requiera. No reutilices las credenciales locales de prueba.

Desde la página de inicio elegí entre enviar un reporte o ver el mapa público. Para reportar, buscá una dirección, una esquina como `Alem y Alfonsín` (también se acepta `esq.` o `&`) o marcá el lugar haciendo clic en el mapa; las coordenadas se guardan automáticamente y no hace falta ingresarlas. Si estás logueada, el formulario usa el nombre y el email confirmado de tu cuenta. Si no, completá al menos un nombre o un email; el reporte con email queda pendiente de confirmación hasta que abras el enlace recibido y luego el equipo podrá revisarlo en `/admin/`. Los reportes sin email quedan directamente pendientes de revisión. La foto es opcional (máximo 5 MB); el selector de archivo tiene estados visuales de cursor, hover y foco. Desde el admin podés aprobarlos o rechazarlos y cambiar su estado. Los reportes aprobados aparecen en <http://127.0.0.1:8000/mapa/>; el mapa público se centra verticalmente en la página y abre sobre Pehuajó. Los reportes con email solo se publican después de confirmar el email. El tema claro/oscuro se recuerda en la página de inicio, el formulario, la confirmación, el mapa y el panel administrativo. Para conservar la preferencia local, abrí siempre la app usando el mismo origen (por ejemplo, no alternes entre `localhost` y `127.0.0.1`).

Después de actualizar el código, aplicá las migraciones con `python manage.py migrate` antes de iniciar la aplicación.

## Preparación para análisis de tesis

Cada reporte tiene un historial de estados en `ReportStatusEvent`. Se guarda un evento inicial al crear el reporte y otro por cada transición guardada en la instancia; se conserva el estado anterior, el nuevo y la fecha. El admin muestra el historial en modo de solo lectura y los cambios de estado no deben hacerse con actualizaciones masivas (`QuerySet.update`), que se bloquean para evitar saltear eventos. La migración crea un punto de partida con el estado vigente para los reportes que ya existían, fechado al momento de migrar. No es posible reconstruir sus transiciones ni sus tiempos anteriores a esa fecha; los cálculos de SLA serán confiables para los cambios capturados desde entonces.

Las coordenadas se contrastan con el polígono oficial del Partido de Pehuajó empaquetado en `reports/data/pehuajo_boundary.geojson`. La geometría se obtuvo el 1 de diciembre de 2026 de la capa `ign:departamento` del [servicio WFS del IGN](https://wms.ign.gob.ar/geoserver/ows?service=WFS&version=2.0.0&request=GetCapabilities), para el código territorial `06609`, en WGS84/EPSG:4326. La [información de capas SIG del IGN](https://www.ign.gob.ar/NuestrasActividades/InformacionGeoespacial/CapasSIG) indica que sus datos se actualizan periódicamente; revisar la fuente y renovar el archivo si cambia el límite oficial.

Los reportes nuevos se marcan como **Dentro del partido** o **Fuera del partido** al guardarse. Los que quedan fuera se conservan y siguen pendientes de revisión del equipo; la validación no los elimina ni decide por sí sola si deben rechazarse. Los reportes que ya existían al aplicar la migración quedan como **Sin verificar**. Para procesarlos, filtrá ese estado en el admin, seleccioná los reportes y ejecutá **Validar ubicación de los reportes seleccionados**. La lista del admin también permite filtrar por el resultado geográfico.

Como siguiente etapa analítica, mantener Django como sistema operativo y cargar de forma incremental los datos necesarios a un data mart separado. El ETL debería ser repetible e idempotente, registrar cada ejecución y consumir el historial de eventos junto con los atributos analíticos requeridos. El mart puede organizarse en hechos de reportes y transiciones, más dimensiones de fecha, categoría y zona.

Los nombres, emails, fotos y texto libre deben permanecer fuera del mart salvo una necesidad de investigación justificada. Las coordenadas exactas también pueden identificar domicilios; publicar resultados agregados por zonas suficientemente grandes y tratar cualquier identificador derivado como seudónimo, no como anonimato garantizado. El mart deberá conservar el resultado de la validación geográfica y distinguir los casos fuera del límite de los que aún no fueron verificados. Para deduplicar, conservar todos los reportes y asignar grupos de posibles duplicados con una regla versionada de categoría, distancia y ventana temporal; validar los umbrales con casos revisados antes de consolidar métricas.

## Estructura inicial

- `config/`: configuración y rutas del proyecto Django.
- `reports/`: formulario público, modelo y administración de reportes.

Los avisos de cambios de estado solo se envían a reportes con email confirmado; los cambios de revisión (aprobar o rechazar) no modifican el estado operativo ni generan ese aviso.

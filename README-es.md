# Apprise

**Un lugar privado para todas sus notificaciones.**

Apprise Server (antes Apprise API) es un centro de notificaciones autoalojado. Guarde todas sus URL de notificación en un solo lugar privado, deje que todas sus herramientas envíen a través de él, y que además envíe sus recordatorios según un calendario.

Guarde sus URL de notificación una sola vez, en un servidor que usted administra. A partir de ahí, cualquier cosa que pueda hacer una solicitud HTTP (Home Assistant, una tarea cron, un flujo de CI, una herramienta de monitoreo o un pequeño script) puede enviar una notificación con una sola llamada, sin saber qué servicios usa ni guardar ninguna de sus contraseñas. Funciona con [Apprise Core](https://github.com/caronc/apprise), por lo que puede llegar a más de 200 servicios de notificación. También puede enviar recordatorios programados en su nombre: una vez, de forma repetida o en un día festivo.

[![Paypal](https://img.shields.io/badge/paypal-donate-green.svg)](https://www.paypal.com/donate/?hosted_button_id=CR6YF7KLQWQ5E)
[![Follow](https://img.shields.io/twitter/follow/l2gnux)](https://twitter.com/l2gnux/)<br/>
[![Discord](https://img.shields.io/discord/558793703356104724.svg?colorB=7289DA\&label=Discord\&logo=Discord\&logoColor=7289DA\&style=flat-square)](https://discord.gg/EGg4rhmpC2)
[![Build Status](https://travis-ci.org/caronc/apprise-api.svg?branch=master)](https://travis-ci.org/caronc/apprise-api)
[![CodeCov Status](https://codecov.io/github/caronc/apprise-api/branch/master/graph/badge.svg)](https://codecov.io/github/caronc/apprise-api)
[![Docker Pulls](https://img.shields.io/docker/pulls/caronc/apprise.svg?style=flat-square)](https://hub.docker.com/r/caronc/apprise)

## Inicio Rápido

```bash
mkdir -p config
docker run --name apprise -p 8000:8000 --user "$(id -u):$(id -g)" -v ./config:/config -e APPRISE_STATEFUL_MODE=simple -e APPRISE_WORKER_COUNT=1 -d caronc/apprise:latest
```

Luego abra `http://localhost:8000/` en su navegador. Consulte [Instalación](#instalación) para ver todas las opciones, o lea la [documentación del servidor](https://appriseit.com/server/) para una guía completa.

## Funciones

*   **Más de 200 servicios de notificación** a través de Apprise Core: Telegram, Discord, Slack, correo electrónico, SMS y muchos más.
*   **Configuraciones guardadas:** guarde sus URL de Apprise bajo un ID de configuración que usted elija ([almacenamiento persistente](#solución-de-almacenamiento-persistente)), o envíe las URL con cada solicitud ([sin estado](#solución-sin-estado)).
*   **Etiquetas:** agrupe sus servicios con etiquetas y notifique solo a los que necesitan saberlo.
*   **Interfaz web:** cree y edite configuraciones, revise lo que se cargó y envíe notificaciones de prueba desde su navegador.
*   **Inicios de sesión y control de acceso:** un inicio de sesión de administrador opcional, además de credenciales y un nivel de acceso para cada configuración.
*   **Valores de plantilla:** mantenga los secretos fuera de una configuración guardada y complételos al enviar una notificación.
*   **Recordatorios programados:** envíe una notificación más tarde: una vez, de forma repetida o en un día festivo ([Recordatorios](#recordatorios)).
*   **Adjuntos:** envíe archivos subidos, o descargados desde una URL, junto con un mensaje.
*   **Privado por diseño:** los mensajes van directamente de su propio servidor a cada servicio, sin intermediarios.
*   **Apprise Mobile:** una [aplicación complementaria para Android e iOS](#apprise-mobile) opcional.

Visite la [documentación del servidor](https://appriseit.com/server/) para ver guías, todos los endpoints y todos los ajustes.

## Cómo Funciona

Por ejemplo, envíe un solo mensaje a la etiqueta `family` y el servidor lo entrega a toda la familia, en el servicio que cada uno ya usa:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-dark.svg">
  <img alt="Una persona envía Dinner's ready! a la etiqueta family en su Apprise Server, que guarda la configuración y transmite el mensaje a Discord, correo electrónico, Home Assistant y Signal" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server.svg">
</picture>

Todo lo que usted ejecuta puede compartir el mismo servidor. Cada uno nombra una etiqueta, y el servidor guarda todas las direcciones y contraseñas en un solo lugar:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-hub-dark.svg">
  <img alt="Home Assistant, Immich, la CLI de Apprise y sus propios scripts envían a un solo Apprise Server, que entrega a Discord, correo electrónico, Home Assistant, ntfy y Telegram" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-hub.svg">
</picture>

También puede recordar cosas por usted. Cree un [recordatorio](https://appriseit.com/server/reminders/), una vez o repetido, y el servidor lo entrega a tiempo a todos los que lo necesitan:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-reminders-dark.svg">
  <img alt="Cuatro recordatorios familiares están guardados en un Apprise Server: la noche de pareja cada viernes, recoger a Kelly del ballet, la bolsa de Danny para dormir en casa de un amigo y salir temprano para el corte de pelo de Tim. El servidor envía cada uno a su hora a ntfy, Signal, Telegram y un altavoz de Home Assistant" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Apprise-server-reminders.svg">
</picture>

La [documentación del servidor](https://appriseit.com/server/#use-cases) tiene más ejemplos, como aplicaciones que ya incluyen Apprise y máquinas que comparten una sola configuración.

## Apprise Mobile

**Apprise Mobile** es la aplicación complementaria de su Apprise Server para Android e iOS. Envíe un mensaje, una foto o un archivo a un destino, a un grupo o a todos los destinos que haya configurado. La aplicación necesita acceso a su propio Apprise Server; no es un servicio de notificaciones independiente.

<a href="https://apps.apple.com/app/id6821633589"><img height="40" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/store-badges/app-store-es.svg" alt="Descargar en el App Store"></a> <a href="https://play.google.com/store/apps/details?id=com.appriseit.mobile"><img height="40" src="https://raw.githubusercontent.com/caronc/apprise-api/master/apprise_api/static/mobile/store-badges/google-play-es.svg" alt="Disponible en Google Play"></a>

Android requiere Android 8.0 o posterior. iPhone y iPad requieren iOS 17.2 o posterior. Consulte la [guía de configuración](https://appriseit.com/mobile/getting-started/) para conectar su servidor.

### Conexión con su Servidor

Una vez instalada la aplicación, abra el *Administrador de Configuración* en su navegador y muestre el código QR **Apprise Mobile Configuración Rápida** de cualquier configuración guardada. Al escanearlo desde la aplicación, se agrega su servidor y se carga esa configuración en un solo paso, sin escribir URL en el teclado del teléfono.

Visite la página de [Apprise Mobile](https://appriseit.com/mobile/) para ver más detalles, capturas de pantalla, y la política de privacidad y los términos de la aplicación.

## Capturas de Pantalla

Hay un pequeño incorporado *Administrador de configuración* a los que se puede acceder opcionalmente a través de su navegador web, lo que le permite crear y guardar tantas configuraciones como desee. Cada configuración se diferencia por una `{KEY}` que usted decida:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-1-dark.png">
  <img alt="Captura de pantalla - Configuración" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-1.png">
</picture>

1. Su *ID de configuración* (`{KEY}`).
2. La pestaña **Configuración**.
3. Sus URL de Apprise, una por línea, cada una con etiquetas opcionales delante.
4. El **Apprise URL Constructor** le ayuda a escribir la URL de cualquier servicio.
5. **Guardar configuración** la guarda en el servidor.

La pestaña *Revisar* muestra las URL de Apprise cargadas desde su configuración, junto con sus etiquetas. Puede definir [Configuraciones de Apprise](https://appriseit.com/getting-started/configuration/) en texto o YAML.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-2-dark.png">
  <img alt="Captura de pantalla - Revisar" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-2.png">
</picture>

1. La pestaña **Revisar**.
2. Seleccione una etiqueta en cualquier entrada; todas las entradas con esa etiqueta se seleccionan con ella.
3. Envíe una prueba rápida a una sola entrada y vea su salida de depuración completa.
4. Cuántas entradas están seleccionadas para el envío.

Una vez que haya guardado su configuración, podrá usar el *Notificación* para enviar sus mensajes a uno o más de los servicios que definió en su configuración. Puedes usar la etiqueta `all` para notificar a todos sus servicios, independientemente de la etiqueta que se les haya asignado de otra manera.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-3-dark.png">
  <img alt="Captura de pantalla - Notificaciones" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-3.png">
</picture>

1. La pestaña **Notificaciones**.
2. Las etiquetas seleccionadas en la pestaña Revisar; también puede agregarlas o quitarlas aquí.
3. El cuerpo es el único campo obligatorio.
4. **Agregar recordatorio** lo envía más tarde, una vez o de forma repetida.
5. **Enviar notificación** lo envía ahora.

El mismo mensaje también se puede enviar más tarde, una vez o de forma repetida. Abra la sección *Recordatorio* debajo de él, elija cuándo empieza y cómo se repite, y guárdelo con *Agregar recordatorio*. A partir de ahí, el servidor lo envía a su hora, incluso con la página cerrada.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-4-dark.png">
  <img alt="Captura de pantalla - Recordatorio" src="https://raw.githubusercontent.com/caronc/apprise-api/master/Screenshot-4.png">
</picture>

1. La sección **Recordatorio**, debajo del mensaje.
2. **Nombre**: cómo aparece en la pestaña Recordatorios y en su calendario.
3. **Idioma**: el idioma de los títulos que Apprise escribe en sus avisos.
4. **Empieza**: la primera vez que se envía, el próximo viernes a las 5:00 PM.
5. **Hacer recurrente** lo repite; deje la fecha de fin vacía para que no termine.
6. **Cada**: con qué frecuencia, aquí cada semana.
7. **Días**: los días de la semana en que se envía, aquí solo el viernes.
8. **Meses**: los meses en que se envía, aquí los doce.
9. **Próximos**: los próximos envíos, para revisarlos antes de guardar.
10. **Avisos**: mensajes cortos enviados antes o después, como 1 día antes.
11. **Agregar recordatorio** lo guarda; el servidor lo envía a su hora.

Al final del día, la GUI simplemente ofrece una interfaz fácil de usar para la misma API con la que los desarrolladores pueden interactuar directamente si lo desean.

## Instalación

Las siguientes opciones deberían permitirle acceder a la API en: `http://localhost:8000/` desde su navegador.

Usando [dockerhub](https://hub.docker.com/r/caronc/apprise) puede hacer lo siguiente:

```bash
# Retrieve container
docker pull caronc/apprise:latest

# Start it up:
# /config is used for a persistent store, you do not have to mount
#         this if you don't intend to use it.
docker run --name apprise \
   -p 8000:8000 \
   -v /var/lib/apprise/config:/config \
   -d caronc/apprise:latest
```

Un `docker-compose.yml` el archivo ya está configurado para otorgarle un entorno simulado listo para la producción instantánea:

```bash
# Docker Compose
docker-compose up
```

### Permisos del Directorio de Configuración

Bajo el capó, un servicio NginX está leyendo/escribiendo sus archivos de configuración como usuario (y grupo) `www-data` que generalmente tiene el identificador de `33`.  En preparación para que no reciba el error: `An error occured saving configuration.` Considere también la posibilidad de configurar su local `/var/lib/apprise/config` permisos como:

```bash
# Create a user/group (if one doesn't already exist) owned
# by the user and group id of 33
id 33 &>/dev/null || sudo useradd \
   --system --no-create-home --shell /bin/false \
    -u 33 -g 33 www-data

# Securely set the directory limiting access to only those who
# are part of the www-data group:
sudo chmod 770 -R /var/lib/apprise/config
sudo chown 33:33 -R /var/lib/apprise/config

# Now optionally add yourself to the group if you wish to be able to view
# contents.
sudo usermod -a -G 33 $(whoami)

# You may need to log out and back in again for the above usermod
# to reflect on you.  Alternatively you can just type the following
# and it will work as a temporary solution:
sudo su - $(whoami)
```

Alternativamente, una solución sucia es simplemente establecer el directorio con permisos completos de lectura / escritura (lo cual no es ideal en un entorno de producción):

```bash
# Grant full permission to the local directory you're saving your
# Apprise configuration to:
chmod 777 /var/lib/apprise/config
```

## Detalles de Dockerfile

Se admiten las siguientes arquitecturas: `386`, `amd64`, `arm/v6`, `arm/v7`y `arm64`. Se pueden utilizar las siguientes etiquetas:

*   `latest`: Apunta a la última compilación estable.
*   `edge`: Apunta al último empuje a la rama maestra.

## URL de Apprise

📣 Para activar una notificación, primero debe definir una o más [URL de Apprise](https://appriseit.com) para respaldar los servicios que desea aprovechar. ¡Apprise admite más de 150 servicios de notificación hoy en día y siempre se está expandiendo para agregar soporte para más! Visite https://appriseit.com para ver la lista cada vez mayor de los servicios admitidos en la actualidad.

## Detalles de la API

### Solución sin Estado

Es posible que algunas personas deseen tener solo una solución de sidecar que requiera el uso de cualquier almacenamiento persistente.  El siguiente punto de enlace de api se puede utilizar para enviar directamente una notificación de su elección a cualquiera de los [servicios soportados por Apprise](https://appriseit.com/services/) sin ningún requisito basado en almacenamiento:

| | de ruta Método | Descripción |
|------------- | ------ | ----------- |
| `/notify/` |  PUBLICAR | Envía una o más notificaciones a las direcciones URL identificadas como parte de la carga útil o a las identificadas en la variable de entorno `APPRISE_STATELESS_URLS`. <br/>*Parámetros de carga útil*<br/>📌 **direcciones URL**: Una o más URL que identifiquen a dónde se debe enviar la notificación. Si este campo no se especifica, una solicitud con un encabezado `X-Apprise-Config-ID` envía mediante esa configuración guardada; de lo contrario, se usa la variable de entorno `APPRISE_STATELESS_URLS`.<br/>📌 **cuerpo**: El cuerpo de su mensaje. Este es un campo obligatorio.<br/>📌 **título**: Opcionalmente, defina un título para que vaya junto con el *cuerpo*.<br/>📌 **tipo**: define el tipo de mensaje que desea enviar.  Las opciones válidas son `info`, `success`, `warning`y `failure`. Si no *tipo* se especifica a continuación `info` es el valor predeterminado utilizado.<br/>📌 **formato**: Opcionalmente, identifique el formato de texto de los datos que está alimentando Apprise. Las opciones válidas son `text`, `markdown`, `html`. Si no se especifica nada, no se aplica ningún formato y el contenido se transmite sin modificar.

Aquí hay un *apátrida* Ejemplo de cómo se podría enviar una notificación (utilizando `/notify/`):

```bash
# Send your notifications directly
curl -X POST -d 'urls=mailto://user:pass@gmail.com&body=test message' \
    http://localhost:8000/notify

# Send your notifications directly using JSON
curl -X POST -d '{"urls": "mailto://user:pass@gmail.com", "body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify
```

### Solución de Almacenamiento Persistente

Puede guardar previamente toda la configuración de Apprise y/o el conjunto de URL de Apprise y asociarlas con un `{KEY}` de su elección. Una vez establecida, la configuración persiste para su recuperación por el `apprise` [Herramienta CLI](https://appriseit.com/guides/) o cualquier otra integración personalizada que haya configurado. El sitio web incorporado viene con una interfaz de usuario que también puede usar para aprovechar estas llamadas a la API. Aquellos que deseen crear su propia aplicación en torno a esto pueden usar los siguientes puntos finales de la API:

| | de ruta Método | Descripción |
|------------- | ------ | ----------- |
| `/add/{KEY}` |  PUBLICAR | Guarda la configuración de Apprise (o el conjunto de direcciones URL) en el almacén persistente.<br/>*Parámetros de carga útil*<br/>📌 **direcciones URL**: Defina una o más URL de Apprise aquí. Utilice una coma y/o espacio para separar una URL de la siguiente.<br/>📌 **configuración**: Proporcione el contenido de una configuración de Apprise basada en YAML o TEXT.<br/>📌 **formato**: Este campo solo es obligatorio si ha especificado el *configuración* parámetro. Se utiliza para indicar al servidor cuál de los tipos de configuración admitidos (Apprise) está pasando. Las opciones válidas son *Mensaje de texto* y *yaml*.
| `/del/{KEY}` |  PUBLICAR | Quita la configuración de Apprise del almacén persistente.
| `/get/{KEY}` |  PUBLICAR | Devuelve la configuración de Apprise del almacén persistente.  Esto se puede utilizar directamente con el *Apprise CLI* y/o el *AppriseConfig()* objeto ([ver aquí para más detalles](https://appriseit.com/getting-started/configuration/)).
| `/notify/{KEY}` |  PUBLICAR | Envía notificaciones a todos los puntos finales que haya configurado previamente asociados a un *{CLAVE}*.<br/>*Parámetros de carga útil*<br/>📌 **cuerpo**: El cuerpo de su mensaje. Este es el *solamente* campo obligatorio.<br/>📌 **título**: Opcionalmente, defina un título para que vaya junto con el *cuerpo*.<br/>📌 **tipo**: define el tipo de mensaje que desea enviar.  Las opciones válidas son `info`, `success`, `warning`y `failure`. Si no *tipo* se especifica a continuación `info` es el valor predeterminado utilizado.<br/>📌 **etiqueta**: Opcionalmente notifique solo a los etiquetados en consecuencia.<br/>📌 **formato**: Opcionalmente, identifique el formato de texto de los datos que está alimentando Apprise. Las opciones válidas son `text`, `markdown`, `html`. Si no se especifica nada, no se aplica ningún formato y el contenido se transmite sin modificar.
| `/resolve/{KEY}` |  POST  | Comprueba URL de Apprise (`{"urls": ...}`) sin contactar con ellas. Devuelve cada URL completa, con sus secretos ocultos y dividida en los campos que lista `/details`. Envíe campos en lugar de una URL para volver a armarla.
| `/attach/{KEY}` |  POST  | Descarga la dirección web de un adjunto (`{"url": ...}`) igual que un envío y devuelve el archivo, o un `424` con `logs` que explica por qué falló. Se aplican las mismas reglas de adjuntos que en `/notify`, y las direcciones de la red local se rechazan salvo que `APPRISE_ATTACH_PREVIEW_INTERNAL` esté activado. Una dirección rechazada también devuelve `reason`, el `setting` que hay que cambiar y un enlace `help`.
| `/json/urls/{KEY}` |  GET | Devuelve un objeto de respuesta JSON que contiene todas las direcciones URL y etiquetas asociadas a la clave especificada.
| `/reminder/{KEY}` |  GET, POST | Lista o agrega [recordatorios](#recordatorios). Consulte [Reminders](https://appriseit.com/server/endpoints/#reminders) para ver todas las rutas de recordatorios y su contenido.

A modo de ejemplo, el `/json/urls/{KEY}` la respuesta podría devolver algo como esto:

```json
{
   "tags": ["devops", "admin", "me"],
   "urls": [
      {
         "url": "slack://TokenA/TokenB/TokenC",
         "tags": ["devops", "admin"]
      },
      {
         "url": "discord://WebhookID/WebhookToken",
         "tags": ["devops"]
      },
      {
         "url": "mailto://user:pass@gmail.com",
         "tags": ["me"]
      }
   ]
}
```

Puede pasar atributos a la `/json/urls/{KEY}` como `privacy=1` que oculta las contraseñas y los tokens secretos al devolver la respuesta.  También puede configurar `tag=` y filtre los resultados devueltos en función de un conjunto de etiquetas separadas por comas. si no `tag=` se especifica, a continuación `tag=all` se utiliza como valor predeterminado.

Aquí hay un ejemplo usando `curl` en cuanto a cómo alguien podría enviar una notificación a todos los asociados con la etiqueta `abc123` (usando `/notify/{key}`):

```bash
# Send notification(s) to a {key} defined as 'abc123'
curl -X POST -d "body=test message" \
    http://localhost:8000/notify/abc123

# Here is the same request but using JSON instead:
curl -X POST -d '{"body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/abc123
```

🏷️ También puede aprovechar *Etiquetado* lo que le permite asociar una o más etiquetas con sus URL de Apprise.  Al hacer esto, las notificaciones solo necesitan ser referidas por su nombre de etiqueta de notificación fácil de recordar, como `devops`, `admin`, `family`etc. Puede agrupar muy fácilmente más de un servicio de notificaciones en el mismo *etiqueta* permitiéndole notificar a un grupo de servicios a la vez.  Esto se logra a través de archivos de configuración ([documentado aquí](https://appriseit.com/getting-started/configuration/)) que se puede guardar en el almacenamiento persistente previamente asociado a un `{KEY}`.

```bash
# Send notification(s) to a {KEY} defined as 'abc123'
# but only notify the URLs associated with the 'devops' tag
curl -X POST -d 'tag=devops&body=test message' \
    http://localhost:8000/notify/abc123

# Here is the same request but using JSON instead:
curl -X POST -d '{"tag":"devops", "body":"test message"}' \
    -H "Content-Type: application/json" \
    http://localhost:8000/notify/abc123
```

### Recordatorios

Guarde una notificación ahora y deje que el servidor la envíe más tarde. Un recordatorio puede enviarse una vez, repetirse según un calendario (cada día laborable a las 9:00, un martes de cada dos, el primero de cada mes) o llegar en un día festivo cada año. Créelos, páuselos y pruébelos desde la pestaña **Recordatorios**, o mediante la API:

```bash
# Every weekday at 9:00 Toronto time, sent to the 'devops' tag of 'abc123'
curl -X POST -H "Content-Type: application/json" \
    -d '{"body": "Stand-up in 5 minutes", "tag": "devops",
         "when": {"tz": "America/Toronto", "cron": "0 0 9 * * Mon-Fri"}}' \
    http://localhost:8000/reminder/abc123
```

Consulte [Reminders](https://appriseit.com/server/reminders/) para ver lo que pueden hacer, y la [referencia de la API](https://appriseit.com/server/endpoints/#reminders) para ver todas las opciones, incluidos los adjuntos, los días festivos y la [resolución de problemas](https://appriseit.com/server/reference/reminder-diagnostics/).

Tras un minuto sin ningún recordatorio pendiente de envío, el planificador que los envía espera en un proceso pequeño hasta que los recordatorios cambian. Consulte [Resource Usage](https://appriseit.com/qa/resource-usage/#reminders) para ver la memoria que utiliza.

### Mensajes de Texto Plano y Encabezados

`/notify` y `/notify/{KEY}` también aceptan el mensaje como el cuerpo completo de la solicitud. El `Content-Type` define su formato:

| Content-Type    | El cuerpo se envía como |
| --------------- | ----------------------- |
| `text/plain`    | Texto                   |
| `text/html`     | HTML                    |
| `text/markdown` | Markdown                |

Agregue `?format=` para usar otro formato. Las solicitudes con cualquier otro `Content-Type`, o sin ninguno, funcionan como antes.

```bash
# Notifica las URL sin etiquetas guardadas en 'abc123'
curl -X POST -H "Content-Type: text/plain" \
    --data-raw 'Deployment completed' \
    http://localhost:8000/notify/abc123

# Sin estado: envía a APPRISE_STATELESS_URLS
curl -X POST -H "Content-Type: text/plain" \
    --data-raw 'Deployment completed' \
    http://localhost:8000/notify
```

Estos encabezados funcionan con cualquier formato de solicitud compatible, incluidos JSON y formularios:

| Encabezado           | Define                                                                  |
| -------------------- | ----------------------------------------------------------------------- |
| `X-Apprise-Title`    | El título                                                               |
| `X-Apprise-Type`     | El tipo: `info`, `success`, `warning` o `failure`                       |
| `X-Apprise-Tag`      | La expresión de etiquetas                                               |
| `X-Apprise-Template` | Valores de plantilla como pares codificados en URL, p. ej. `api_key=abc&room=ops` |

```bash
curl -X POST \
    -H "Content-Type: text/plain" \
    -H "X-Apprise-Title: Deployment Status" \
    -H "X-Apprise-Type: success" \
    -H "X-Apprise-Tag: devops" \
    --data-raw 'Deployment completed successfully' \
    http://localhost:8000/notify/abc123
```

Cuando el mismo campo se envía más de una vez, se usa el primero que se encuentre:

1. El contenido JSON o de formulario.
2. El encabezado `X-Apprise-*`.
3. La cadena de consulta (`?title=`, `?type=`, `?tag=`).

Sin etiqueta, una solicitud con estado notifica solo las URL que no tienen etiqueta, igual que la CLI de Apprise. Las reglas de etiquetas de las configuraciones `locked` y `public` se aplican sin importar de dónde venga la etiqueta.

### Notas de la API

*   `{KEY}` debe contener letras o números, con una longitud máxima de 128 bytes. Además de esto, el subrayado (`_`) y guión (`-`) también se aceptan. Se recomiendan letras simples (`a-z`). Las de otros idiomas también funcionan y ocupan de 2 a 4 bytes cada una, pero no se aceptan los signos separados de acento o de vocal, como en hindi y tailandés.
*   Especifique el `Content-Type` de `application/json` Para utilizar la compatibilidad con JSON, de lo contrario, el formato esperado predeterminado es `application/x-www-form-urlencoded` (ya sea que se especifique o no).
*   No se requiere autenticación (o cifrado SSL) para usar esta API; esto es por diseño. La intención aquí es ser un microservicio ligero y rápido.
*   No hay dependencias adicionales (como requisitos de base de datos, etc.) si decide utilizar el almacén persistente opcional (montado como `/config`).

### Variables de Entorno

El uso de variables de entorno le permite proporcionar anulaciones a la configuración predeterminada.

| | variable Descripción |
|--------------------- | ----------- |
| `APPRISE_CONFIG_DIR` | Define una ubicación de almacén persistente (opcional) de todos los archivos de configuración guardados. Por defecto:<br/> - La configuración se escribe en el `apprise_api/var/config` cuando se utiliza el *Django* `manage runserver` Guión. Sin embargo, para la ruta de acceso para el contenedor es `/config`.
| `APPRISE_STATELESS_URLS` | Para una solución no persistente, puede aprovechar esta variable global. Use esto para definir un conjunto predeterminado de URL de Apprise para notificar cuando se usan llamadas a la API a `/notify`.  Si no `{KEY}` se define al llamar `/notify` a continuación, se utilizan las URL definidas aquí en su lugar. De forma predeterminada, no se define nada para esta variable.
| `APPRISE_STATEFUL_MODE` | Esto se puede configurar en los siguientes modos posibles:<br/>📌 **picadillo**: Este es también el valor predeterminado.  Almacena la configuración del servidor en un formato hash que se puede indexar y comprimir fácilmente.<br/>📌 **sencillo**: La configuración se escribe directamente en el disco utilizando el comando `{KEY}.cfg` (si `TEXT` basado) y `{KEY}.yml` (si `YAML` basado).<br/>📌 **Deshabilitado**: Denegar directamente cualquier consulta de lectura/escritura al almacén con estado de los servidores.  Desactive efectivamente la función Apprise Stateful por completo.
| `APPRISE_REMINDER_ENABLED` | Establezca `no` para desactivar los recordatorios (notificaciones guardadas ahora y enviadas más tarde). El valor predeterminado es `yes`.
| `APPRISE_REMINDER_WORKERS` | El número de recordatorios que se pueden enviar al mismo tiempo. El valor predeterminado es `8`.
| `APPRISE_REMINDER_GRACE` | Cuántos segundos de retraso puede tener un recordatorio y aun así enviarse, por ejemplo después de un reinicio. Los más antiguos se omiten. El valor predeterminado es `3600` (1 hora).
| `APPRISE_REMINDER_URLS_MAX` | El número máximo de URL de Apprise que puede guardar un recordatorio, `0` las desactiva. El valor predeterminado es `100`.
| `APPRISE_REMINDER_MAX` | El número máximo de recordatorios de un Config ID, para todos salvo el administrador. El valor predeterminado es `100`.
| `APPRISE_REMINDER_USER_MIN_INTERVAL` | El mínimo de segundos entre envíos de un recordatorio repetido, para todos salvo el administrador. `0` o `1` no fija ningún límite. El valor predeterminado es `60`.
| `APPRISE_REMINDER_ATTACH_QUOTA` | El espacio máximo, en MB, que pueden ocupar los adjuntos guardados con los recordatorios de un Config ID, para todos salvo el administrador. `0` desactiva los adjuntos de los recordatorios, incluidas las direcciones web. El valor predeterminado es `50`.
| `APPRISE_REMINDER_STORE_MAX` | El espacio máximo, en MB, que pueden ocupar juntos todos los adjuntos guardados de recordatorios del servidor, para todos salvo el administrador. `0` no fija ningún límite. El valor predeterminado es `1024`.
| `APPRISE_REMINDER_IDLE_DAYS` | Pausa los recordatorios de un Config ID después de esta cantidad de días sin uso. El valor predeterminado es `0` (nunca pausar).
| `APPRISE_REMINDER_PRUNE_DAYS` | Días que se conserva un recordatorio terminado (sin nada más que enviar) antes de que la poda lo elimine. El valor predeterminado es `7`.
| `APPRISE_CONFIG_LOCK` | Bloquea el alojamiento de su API para que ya no pueda eliminar/actualizar/acceder a información con estado. Se sigue haciendo referencia a la configuración cuando se realizan llamadas con estado a `/notify`.  La idea de este cambio es permitir que alguien establezca su configuración (Apprise) y luego, como táctica de seguridad adicional, puede optar por bloquear su configuración (en un estado de solo lectura). Aquellos que usan la herramienta APprise CLI aún pueden hacerlo, sin embargo, el `--config` (`-c`) ya no hará referencia correctamente a este punto de acceso. Sin embargo, puede utilizar el `apprise://` plugin sin ningún problema ([ver aquí para más detalles](https://appriseit.com/services/apprise_api/)). De forma predeterminada, el valor predeterminado es `no` y, sin embargo, se puede establecer en `yes` simplemente definiendo la variable global como tal.
| `APPRISE_DENY_SERVICES` | Un conjunto de entradas separadas por comas que identifican a qué plugins denegar el acceso. Solo necesita identificar una entrada de esquema asociada con un complemento para, a su vez, deshabilitarlo todo.  Por lo tanto, si desea deshabilitar el `glib` plugin, no es necesario incluir adicionalmente `qt` también ya que se incluye como parte de la (`dbus`) paquete; en consecuencia, especificando `qt` a su vez deshabilitaría el `glib` módulo también (otra forma de realizar la misma tarea).  Para excluir/deshabilitar más el único servicio ascendente, simplemente especifique entradas adicionales separadas por un `,` (coma) o ` ` (espacio). El `APPRISE_DENY_SERVICES` Las entradas se omiten si el `APPRISE_ALLOW_SERVICES` está identificado. De forma predeterminada, esto se inicializa en `windows, dbus, gnome, macosx, swiftdialog, syslog, cups, ipp` (bloqueando la emisión de acciones locales dentro del contenedor docker e impidiendo que se imprima en las impresoras de su red) Una entrada que no es un esquema conocido (como un error tipográfico) se ignora; se registra una advertencia una sola vez y el servidor sigue funcionando.
| `APPRISE_ALLOW_SERVICES` | Un conjunto de entradas separadas por comas que identifican a qué plugins permitir el acceso. De todos modos, solo puede usar caracteres alfanuméricos, como lo es la restricción de los esquemas de Apprise (schema://).  Para incluir exclusivamente más el único servicio ascendente, simplemente especifique entradas adicionales separadas por un `,` (coma) o ` ` (espacio). El `APPRISE_DENY_SERVICES` Las entradas se omiten si el `APPRISE_ALLOW_SERVICES` está identificado. Una entrada que no es un esquema conocido (como un error tipográfico) se ignora; se registra una advertencia una sola vez y el servidor sigue funcionando.
| `APPRISE_ASSET_<NAME>` | Define la opción del [asset de Apprise](https://appriseit.com/library/assets/) indicada por `<NAME>` en minúsculas, por ejemplo `APPRISE_ASSET_APP_ID=Operations` para `app_id`. Prevalece sobre cualquier otra variable que defina la misma opción. Una opción desconocida, o un valor que Apprise rechaza, impide que el servidor arranque.
| `APPRISE_ALLOW_URLS` | Las direcciones web desde las que este servidor puede descargar: adjuntos, archivos que nombra una URL de notificación (como `template=`) y líneas `include` de la configuración. Separe las entradas con comas o espacios; los comodines `*` y `?` funcionan. El valor predeterminado es `*` (cualquier dirección).
| `APPRISE_REJECT_URLS` | Direcciones web desde las que este servidor nunca descarga. Siempre prevalece sobre `APPRISE_ALLOW_URLS`. Separe las entradas con comas o espacios; los comodines `*` y `?` funcionan. El valor predeterminado es `127.0.* localhost*`. Añada la palabra clave `internal` para rechazar también cualquier dirección que se resuelva a una red privada (loopback, dispositivos de la LAN, metadatos de la nube); está desactivada de forma predeterminada porque también bloquea su propia LAN.
| `APPRISE_ATTACH_PREVIEW_INTERNAL` | Establezca `yes` para que la vista previa de adjuntos (`/attach`) descargue desde direcciones de la red local, como una cámara de su LAN. El valor predeterminado es `no`.
| `APPRISE_ALLOW_PATHS` | Las carpetas de este servidor cuyos archivos pueden leer las URL de notificación (`template=`, `keyfile=`) y las líneas `include` de las configuraciones guardadas. Separe las entradas con comas. `*` permite todas las carpetas; también funcionan comodines como `/home/*/apprise` (una carpeta) o `/home/**/apprise` (cualquier profundidad). Cualquiera que pueda enviar o guardar una URL de notificación puede leer los archivos de estas carpetas, así que solo permita carpetas pensadas para compartirse. El valor predeterminado está vacío (ningún archivo local).
| `APPRISE_REJECT_PATHS` | Carpetas dentro de las permitidas cuyos archivos se siguen rechazando, o nombres simples (como `.git` o `.config`) rechazados en cualquier parte de una ruta. Siempre prevalece sobre `APPRISE_ALLOW_PATHS`. Las carpetas propias de este servidor (`APPRISE_CONFIG_DIR`, `APPRISE_STORAGE_DIR` y `APPRISE_ATTACH_DIR`) también se rechazan siempre. El valor predeterminado está vacío.
| `SECRET_KEY`       | Una variable de Django que actúa como un *sal* para la mayoría de las cosas que requieren seguridad. Esta API lo utiliza para las secuencias hash al escribir los archivos de configuración en el disco (`hash` modo solamente).
| `ALLOWED_HOSTS`    | Una lista de cadenas que representan los nombres de host/dominio que esta API puede servir. Esta es una medida de seguridad para evitar ataques de encabezado de host HTTP, que son posibles incluso en muchas configuraciones de servidor web aparentemente seguras. De forma predeterminada, se establece en `*` permitiendo cualquier host. Utilice el espacio para delimitar más de un host.
| `APPRISE_RECURSION_MAX` | Esto define el número de veces que un servidor api de Apprise puede (recursivamente) llamar a otro.  Esto es para apoyar y mitigar el abuso a través de [el `apprise://` esquema](https://appriseit.com/services/apprise_api/) para aquellos que eligen usarlo. Cuando se aprovecha correctamente, puede aumentar este valor (máximo de recursividad) y equilibrar con éxito la carga del manejo de muchas solicitudes de notificación a través de muchos servidores API adicionales.  De forma predeterminada, este valor se establece en `1` (uno).
| `BASE_URL`    | Aquellos que alojan la API detrás de un proxy que requiere una subruta para obtener acceso a esta API también deben especificar esta ruta aquí.  De forma predeterminada, esto no está configurado en absoluto.
| `LOG_LEVEL`    | Ajuste el nivel de registro a la consola. Los valores posibles son `CRITICAL`, `ERROR`, `WARNING`, `INFO`y `DEBUG`.
| `DEBUG`            | De forma predeterminada, el valor predeterminado es `no` y, sin embargo, se puede establecer en `yes` simplemente definiendo la variable global como tal.

## Entorno de Desarrollo

Inicie un servidor de desarrollo a partir de una copia del código con [tox](https://tox.wiki/):

```bash
git clone https://github.com/caronc/apprise-api.git
cd apprise-api

# Inicia el servidor de desarrollo en modo de depuración:
tox -e runserver
# Luego visite: http://localhost:8000/

# Ejecuta las pruebas unitarias y las comprobaciones de estilo:
tox -e test,lint
```

Consulte [DEVELOPMENT.md](./DEVELOPMENT.md) (en inglés) para usar Docker Compose, crear su propia imagen, trabajar con las traducciones o prescindir de tox. Consulte [CONTRIBUTING.md](./CONTRIBUTING.md) (en inglés) para enviar un cambio.

## Integración con Apprise

Primero tendrás que tenerlo instalado:

```bash
# install apprise into your environment
pip install apprise
```

### Ejemplo de Extracción con la CLI de Apprise

Un escenario en el que desea sondear la API para su configuración:

```bash
# A simple example of the Apprise CLI
# pulling down previously stored configuration
apprise -vvv --body="test message" --config=http://localhost:8000/get/{KEY}
```

También puede aprovechar el `import` parámetro admitido en los archivos de configuración de Apprise si `APPRISE_CONFIG_LOCK` no está configurado en el servidor al que está accediendo:

```nginx
# Linux users can place this in ~/.apprise
# Windows users can place this info in %APPDATA%/Apprise/apprise

# Swap {KEY} with your apprise key you configured on your API
import http://localhost:8000/get/{KEY}
```

Ahora solo obtendrá automáticamente el archivo de configuración sin la necesidad de la `--config` interruptor:

```bash
# Configuration is automatically loaded from our server.
apprise -vvv --body="my notification"
```

Si utilizó el etiquetado, puede notificar al servicio específico de la siguiente manera:

```bash
# Configuration is automatically loaded from our server.
apprise -vvv --tag=devops --body="Tell James GitLab is down again."
```

Si su servidor tiene el `APPRISE_CONFIG_LOCK` set, aún puede aprovechar [el `apprise://` plugin](https://appriseit.com/services/apprise_api/) para activar nuestras notificaciones guardadas previamente:

```bash
# Swap {KEY} with your apprise key you configured on your API
apprise -vvv --body="There are donut's in the front hall if anyone wants any" \
   apprise://localhost:8000/{KEY}
```

Alternativamente, podemos configurar esto en un archivo de configuración e incluso vincular nuestras etiquetas locales a nuestras etiquetas ascendentes de la siguiente manera:

```nginx
# Linux users can place this in ~/.apprise
# Windows users can place this info in %APPDATA%/Apprise/apprise

# Swap {KEY} with your apprise key you configured on your API
devteam=apprise://localhost:8000/{KEY}?tags=devteam

# the only catch is you need to map your tags on the local server to the tags
# you want to pass upstream to your Apprise Server using this method.
# In the above we tied the local keyword `friends` to the apprise server using the tag `friends`
```

Podríamos activar nuestra notificación a nuestros amigos ahora como:

```bash
# Trigger our service:
apprise -vvv --tag=devteam --body="Guys, don't forget about the audit tomorrow morning."
```

### Ejemplo de Extracción con AppriseConfig()

Uso del [Biblioteca de Python de Apprise](https://github.com/caronc/apprise), puede acceder y cargar fácilmente su configuración guardada fuera de esta API para usarla en futuras notificaciones.

```python
import apprise

# Point our configuration to this API server:
config = apprise.AppriseConfig()
config.add('http://localhost:8000/get/{KEY}')

# Create our Apprise Instance
a = apprise.Apprise()

# Store our new configuration
a.add(config)

# Send a test message
a.notify('test message')
```

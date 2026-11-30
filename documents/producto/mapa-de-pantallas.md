# Mapa de pantallas de OneCreator (MVP)

Este documento lista **todas** las pantallas, estados y diálogos del producto, con una decisión tomada para cada una. Es la base para el diseño y para el frontend. El diseño de todas las pantallas está en el [canvas de diseño](https://claude.ai/artifact/Qj7y6R7mVSAtHPpNRkWiaC), y el sistema visual (colores, tipografía, componentes) está en [`diseno/`](diseno/README.md). Si algo no está acá, no está decidido: se agrega acá antes de diseñarlo o construirlo.

Cada pantalla tiene:

- **Para qué** sirve y **quién** la usa.
- **Qué muestra** y **qué se puede hacer**.
- **Estados**: cargando, vacío, error y los propios de la pantalla.
- **Móvil**: qué cambia en pantallas chicas.
- **API**: qué existe hoy en el backend.

Leyenda de API: ✅ existe · ⚠️ existe en parte · ❌ falta. Los huecos están juntos en la [sección 8](#8-huecos-de-backend).

---

## 1. Decisiones globales

### 1.1 Estructura de la app

- **Barra superior, sin barra lateral.** Hay dos filas:
  - Fila 1: logo, selector de workspace, saldo de tokens, botón **Nuevo proyecto**, notificaciones y avatar.
  - Fila 2: pestañas **Proyectos · Publicaciones · Brand kits · Uso y facturación · Ajustes**.
- **Pantallas de detalle** (un proyecto, un clip): llevan un encabezado con migas (`Proyectos / Nombre del proyecto`) y sus propias pestañas debajo.
- **Ancho:** el contenido se centra con un máximo de 1200 px. Las pantallas de trabajo (revisión y editor) usan todo el ancho.

### 1.2 Estilo visual

- Estética sobria tipo Vercel: fondo neutro, bordes finos, mucho aire, poco color.
- **Un solo color de acento** para acciones principales y foco; lo define el sistema visual del canvas. Los colores de estado (verde, ámbar, rojo, azul) se usan solo para estados.
- **Tipografía:** Geist Sans para texto, y también para montos, costos, duraciones y fechas, con cifras de ancho fijo. Geist Mono se usa solo para los tiempos de las pantallas de edición (transcripción, línea de tiempo, inicio y fin) y para los atajos de teclado.
- **Tema:** oscuro por defecto, porque el video se ve mejor sobre fondo oscuro. También hay claro, y la opción **Sistema** está en Perfil. Cada pantalla se diseña en los dos temas.
- **Íconos:** un solo set de línea, de 16 px y 20 px.

### 1.3 Idioma y formatos

- Español rioplatense con voseo: "Subí tu video", "Revisá los clips".
- Fechas: `24 nov 2026, 14:30`, en la zona horaria del navegador. El backend guarda `publish_at` en UTC.
- Duraciones: `1:05:32` o `0:41`. Tokens: hasta 2 decimales, sin decimales si el valor es entero (`120 tokens`, `12,50 tokens`).

### 1.4 Actualización en vivo

- Las pantallas con algo en curso consultan el backend cada **5 segundos**: un proyecto en ingesta o render, o publicaciones en cola.
- La consulta se pausa si la pestaña del navegador no está visible y se detiene cuando el estado es final.
- No hay websockets en el MVP.

### 1.5 Tokens y costos

- El saldo **disponible** (`Wallet.available_balance`) siempre está visible en la barra superior. Al pasar el mouse se ve también el **reservado** (`reserved_balance`).
- **Toda acción paga muestra el costo antes de confirmarse.** Después de confirmar, el costo queda como "reservado" hasta que termina el trabajo.
- **Si un trabajo falla, se informa la devolución** en la pantalla del proyecto ("Te devolvimos 120 tokens") y en Movimientos.
- **Estimación del costo:** se calcula en el navegador con la misma fórmula del backend (`PricingEngine.calculate_render_cost`) y la duración que lee el navegador del archivo. El cobro real lo decide el backend al crear el proyecto. Para no copiar los valores de la fórmula, el frontend los lee de `GET /api/v1/pricing/` (✅).

### 1.6 Planes

- **Lo que el plan no incluye se ve igual, bloqueado:** con candado, el texto "Disponible en el plan X" y un link a Planes. Nunca se oculta.
- Qué controla cada campo de `SubscriptionPlan`:

| Campo del plan | Dónde se nota | Qué pasa en la UI |
|---|---|---|
| `max_video_duration_seconds` | Nuevo proyecto, al elegir el archivo | Si el video es más largo, se muestra un error antes de subir: "Tu plan acepta videos de hasta 30 min". Hay link a Planes. |
| `max_resolution` | Selector de resolución | Las opciones por encima del plan aparecen con candado. |
| `has_watermark` | Resumen de costo, preview de clips | Se muestra la nota "Tu plan agrega marca de agua" con link a Planes. |
| `allow_scheduling` | Publicar | "Programar" queda con candado; "Publicar ahora" sigue disponible. |
| `allow_crossposting` | Publicar | Se puede elegir una sola red por publicación; las demás quedan con candado. |
| `allow_social_accounts` | Publicar, Ajustes › Redes sociales, Conectar red | Sin él (Gratis), "Conectar" y "Reconectar" quedan con candado y el diálogo de conectar lo explica. Lo que ya estaba conectado sigue publicando y se puede desconectar. |
| `has_seo_optimization` | Nuevo proyecto (SEO) | El interruptor de SEO queda con candado. |
| `has_thumbnail_engine` | — | Las miniaturas con IA no están en el MVP. |
| `base_discount_rate` | Planes, resumen de costo | Se muestra "Incluye 10% de descuento en tokens". |
| `max_members` | Ajustes › Miembros | Al llegar al límite, "Invitar" se desactiva y explica por qué. |

### 1.7 Roles y permisos

Roles del workspace: **Dueño** (`Workspace.owner`) y los de `WorkspaceMember.role`: **Admin**, **Editor** y **Lector**.

| Acción | Dueño | Admin | Editor | Lector |
|---|:-:|:-:|:-:|:-:|
| Ver proyectos, clips y publicaciones | ✓ | ✓ | ✓ | ✓ |
| Descargar clips | ✓ | ✓ | ✓ | ✓ |
| Crear proyectos (gasta tokens) | ✓ | ✓ | ✓ | — |
| Revisar, aprobar y renderizar | ✓ | ✓ | ✓ | — |
| Publicar y programar | ✓ | ✓ | ✓ | — |
| Borrar proyectos | ✓ | ✓ | solo los propios | — |
| Crear y editar brand kits | ✓ | ✓ | ✓ | — |
| Conectar y desconectar redes sociales | ✓ | ✓ | — | — |
| Invitar, quitar y cambiar roles | ✓ | ✓ | — | — |
| Ver saldo | ✓ | ✓ | ✓ | ✓ |
| Comprar tokens, cambiar plan, ver movimientos | ✓ | ✓ | — | — |
| Renombrar el workspace | ✓ | ✓ | — | — |
| Borrar o transferir el workspace | ✓ | — | — | — |

- **Cómo se ve:** lo que el rol no permite se muestra deshabilitado, con un tooltip que dice "Pedile acceso a un admin". Los botones no se ocultan, salvo en Ajustes, donde las secciones de admin no aparecen para Editor ni Lector.
- **API:** la API aplica esta tabla sobre el workspace activo, que viaja en el header `X-Workspace-Id` (solo cuentan el dueño y los miembros activos; una invitación pendiente no da acceso). A quien no le alcanza el rol le responde 403 con una frase en español, que la app muestra tal cual: "Con el rol Lector podés ver, pero no crear ni cambiar nada. Pedile acceso a un admin.", "Solo el dueño o un admin del espacio pueden hacer esto. Pedile acceso a un admin.", "Solo el dueño del espacio puede hacer esto." y "Como Editor solo podés borrar los proyectos que subiste vos.". Nunca abre el diálogo de límite del plan (D3).

### 1.8 Estados comunes

- **Cargando:** esqueletos con la forma del contenido. Nunca un spinner de pantalla completa.
- **Vacío:** una frase de qué va acá, una acción principal y nada más.
- **Error de red:** un banner arriba del contenido que dice "No pudimos conectar" y tiene un botón Reintentar. Lo que ya se ve queda visible.
- **Mensajes cortos (toasts):** abajo a la derecha, 5 s. Se usan para confirmar acciones ("Clip descargado") y errores puntuales.
- **Tooltips y menús:** se dibujan por encima de todo lo demás (la capa superior del navegador). No los recorta una tarjeta, una tabla ni un panel con scroll, y se acomodan para no salirse de la ventana. Si su botón sale de la vista, el menú se cierra y el tooltip se esconde hasta que vuelve. Un diálogo que se abre después los tapa.

### 1.9 Móvil

- Puntos de corte: < 640 px (móvil), 640–1024 px (tablet), > 1024 px (escritorio).
- En el móvil se puede hacer todo lo que importa fuera del escritorio: ver estados, revisar y aprobar clips, descargar, publicar, ver saldo y subir un video desde el teléfono.
- **El editor de clip funciona en una versión simplificada** con un aviso: "Para editar con más detalle, usá una computadora".
- **Barra superior en el móvil:**
  - Se ven el logo, el saldo y el avatar.
  - El selector de workspace y las notificaciones pasan al menú del avatar.
  - Las pestañas quedan en una fila con scroll horizontal.
  - **Nuevo proyecto** es un botón fijo abajo a la derecha.

### 1.10 Accesibilidad

- Contraste AA en los dos temas.
- Foco visible en todos los elementos.
- Todo se puede usar con el teclado.
- El reproductor tiene atajos: espacio, ← y →, `I` (marcar inicio) y `O` (marcar fin).
- El menú de comandos abre con ⌘K o Ctrl+K.

### 1.11 Notificaciones

- **Dentro de la app** (campana) y por **email** en estos casos:
  - El proyecto está listo para revisar.
  - El render terminó.
  - El proyecto falló, con la devolución.
  - Una publicación falló.
  - El saldo está por debajo de lo que cuesta un video promedio.
- El usuario puede apagar los emails por tipo en Perfil › Notificaciones.
- Dentro de la app también se avisa cuando un pago (compra de tokens o cambio de plan) se aprueba o se rechaza, a quien lo inició. No tiene email.
- **Saldo bajo:** se avisa cuando una reserva deja el saldo disponible por debajo del umbral que ya usa la web (`low_balance_threshold` de `GET /wallet/`: 20 minutos a 720p con el descuento del plan). Se avisa una sola vez; vuelve a avisar recién después de que el saldo sube al umbral o más y cae otra vez.
- **Publicación fallida:** se avisa cuando una publicación programada termina en error: la red la rechazó, no se sabe si salió, se agotaron los reintentos, la cuenta no está conectada, o falló el texto con IA de una que iba a salir sin texto. Una vez por falla; si se reintenta y vuelve a fallar, avisa de nuevo. El título nombra el clip y la red («La remontada: no se pudo publicar en TikTok»; «…: no sabemos si se publicó en TikTok» cuando pudo haber salido) y el cuerpo es el mismo texto que muestra Publicaciones para ese error. Si al desconectar una red fallan varias publicaciones, se avisa una sola vez por todas («Se desconectó TikTok: 3 publicaciones no van a salir»). Si fallan muchas seguidas, después de la tercera en 10 minutos hay un solo aviso más («Fallaron varias publicaciones en pocos minutos»).
- **Los emails no llevan nada que haya escrito un usuario:** ni el título del proyecto, ni el nombre del workspace, ni nombres de personas. Dicen qué pasó, cuánto se devolvió (con el mismo texto que la campana) y llevan el link. Solo se mandan a cuentas con el email verificado. Sus links llevan el workspace (`?espacio=<id>`): la web cambia a ese workspace al abrirlos, si la persona es miembro.
- **API:** ✅ la campana: `GET /api/v1/notifications/`, `POST /notifications/:id/read/` y `POST /notifications/read-all/`, y el email de cada una menos los pagos, según las preferencias. La campana avisa de: listo para revisar, render terminado, proyecto fallido, publicación fallida, saldo bajo y pagos. Un render que se detuvo entero no avisa.

### 1.12 Qué es real en la demo

La demo corre la web en modo híbrido: `DEMO_API_REAL` (`docker-compose.demo.yml`) dice qué responde el backend y qué responde un mock en el navegador.

| Qué | Demo local | Demo en la nube con `AYRSHARE_API_KEY` |
|---|---|---|
| Cuenta, workspaces, miembros e invitaciones | Real | Real |
| Proyectos, revisión, clips, render, detener el render, renderizar de nuevo, vista previa y descargas | Real | Real |
| Brand kits, billetera, movimientos, planes y notificaciones | Real | Real |
| Comprar tokens y cambiar de plan | Real, con el pago simulado: el checkout de prueba (`/dev/checkout`) aprueba o rechaza y no cobra nada | Igual |
| Redes sociales (H3) y Conectar red (D6) | Mock: no conecta ninguna cuenta | Real: conecta la cuenta de verdad |
| Publicar (E1) y Publicaciones (E2) | Mock: no sale nada a ninguna red, y Clips no cuenta esas publicaciones | Real: **publica de verdad**. En TikTok solo se puede elegir «Solo yo», salvo que se instale con `--tiktok-publico` |

- El instalador de la nube (`docker/cloud/instalar.sh`) suma `social` a la lista cuando le das la key; con `--sin-redes` vuelve a los mocks.
- El recorrido y lo que conviene decir al presentar están en los runbooks: [demo local](../runbooks/demo.md) y [demo en la nube](../runbooks/demo-en-la-nube.md).

---

## 2. Mapa del sitio

```mermaid
flowchart TD
    subgraph publico["Público"]
        login["Iniciar sesión"]
        registro["Crear cuenta"]
        verificar["Verificar email"]
        recuperar["Recuperar contraseña"]
        invitacion["Aceptar invitación"]
        precios["Precios"]
    end
    subgraph app["App (con sesión)"]
        onboarding["Bienvenida (primera vez)"]
        proyectos["Proyectos"]
        nuevo["Nuevo proyecto"]
        proyecto["Proyecto"]
        revision["Revisión de clips"]
        clips["Clips"]
        editor["Editor de clip"]
        publicar["Publicar (panel)"]
        publicaciones["Publicaciones"]
        brandkits["Brand kits"]
        brandkit["Editar brand kit"]
        uso["Uso y facturación"]
        ajustes["Ajustes del workspace"]
        perfil["Perfil"]
    end
    login --> proyectos
    registro --> verificar --> onboarding --> nuevo
    invitacion --> proyectos
    proyectos --> nuevo --> proyecto
    proyectos --> proyecto
    proyecto --> revision --> clips
    proyecto --> clips --> editor
    clips --> publicar --> publicaciones
    brandkits --> brandkit
    uso --> precios
```

**Rutas:**

- **Público:** `/login`, `/registro`, `/verificar`, `/recuperar`, `/invitacion` (en los tres links de email, verificar, recuperar e invitación, el token va en `#token=…`), `/precios`.
- **Primera vez:** `/bienvenida`.
- **Proyectos:** `/proyectos`, `/proyectos/nuevo`, `/proyectos/:id` (Resumen), `/proyectos/:id/revision`, `/proyectos/:id/clips`, `/proyectos/:id/clips/:clipId`, `/proyectos/:id/resultado` (solo "Editar el video completo"), `/proyectos/:id/transcripcion` y `/proyectos/:id/actividad`.
- **Uso:** `/uso`, `/uso/movimientos`, `/uso/planes`, `/uso/comprar` y `/uso/comprar/resultado`.
- **Ajustes y cuenta:** `/ajustes`, `/ajustes/miembros`, `/ajustes/redes`, `/perfil` y `/perfil/notificaciones`.
- **Resto:** `/publicaciones`, `/brand-kits`, `/brand-kits/:id`, `/sin-permiso` y `/mantenimiento`.
- La ruta y el archivo de cada pantalla están en [`front/ROUTES.md`](../../front/ROUTES.md).

---

## 3. Estado del proyecto: qué ve el usuario

El estado visible se arma con tres campos de `VideoProject`:

- `status`.
- `pipeline_stage`: la **última etapa terminada**.
- `pipeline_stage_status`: el estado de cada etapa. Puede ser `running`, `completed`, `failed` o `pending_capacity`.

| Condición | Etiqueta | Color | Texto debajo | Acción principal |
|---|---|---|---|---|
| `status=uploaded` | En cola | neutro | "Tu video está en la fila para procesarse." | — |
| `ingesting`, etapa `uploaded` | Preparando el video | azul | "Paso 1 de 4" | — |
| `ingesting`, etapa `audio_extracted` | Transcribiendo | azul | "Paso 2 de 4" | — |
| `ingesting`, etapa `transcribed` | Revisando el contenido | azul | "Paso 3 de 4" | — |
| `ingesting`, etapa `moderated` | Eligiendo los mejores momentos | azul | "Paso 4 de 4" | — |
| alguna etapa en `pending_capacity` | En espera | ámbar | "Hay mucha demanda. Tu video sigue en la fila y arranca solo; no tenés que hacer nada." | — |
| `awaiting_approval` | Listo para revisar | acento | "Encontramos N clips." | **Revisar clips** |
| `rendering` | Renderizando | azul | "3 de 8 clips listos" | — |
| `completed` | Listo | verde | "N clips listos." | **Ver clips** |
| `partial` | Listo con errores | ámbar | "N clips listos y M no se pudieron generar." | **Ver clips** |
| `failed` | Error | rojo | El mensaje que corresponde según la [sección 4](#4-errores-qué-mensaje-ve-el-usuario) y, si hubo devolución, "Te devolvimos X tokens". | **Crear de nuevo** (abre Nuevo proyecto con la misma configuración) |

- La etapa `clips_selected` (despachando el render) se muestra como "Renderizando".
- Mientras el proyecto renderiza, la cabecera suma el botón **Detener render** (ver el diálogo [Detener render](#detener-render)). No es la acción principal.
- **Un proyecto que muestra "Listo para revisar" nunca vuelve atrás.** Si una etapa reintenta después de un error transitorio, la etiqueta sigue siendo la misma y el texto lo dice: «Paso 4 de 4 · Reintentando (2 de 4)… · faltan ≈ 45 s para revisar» en la cabecera del proyecto, «Reintentando» en el paso de la línea de tiempo y «Reintentando (2 de 4)…» en la fila de la lista (`retry` de la API). El estimado ya cuenta la espera hasta el próximo intento.

---

## 4. Errores: qué mensaje ve el usuario

El pipeline guarda en `pipeline_error_code` el nombre de la excepción. El frontend lo traduce a estos mensajes:

| `pipeline_error_code` | Mensaje |
|---|---|
| `UnsafeContentError` | "No podemos procesar este video porque su contenido no cumple nuestras políticas. Si creés que es un error, escribinos." |
| `CapacityTimeoutError` | "Hay mucha demanda en este momento y no pudimos procesar tu video. Volvé a intentarlo en unos minutos." |
| `AINoSpeechDetectedError` | "No encontramos voz en el video. OneCreator elige clips a partir de lo que se dice." |
| `AIEmptySelectionError` | "No encontramos momentos que funcionen como clips. Probá con otro video o cambiá el criterio." |
| `SoftTimeLimitExceeded` | "El video tardó demasiado en procesarse. Probá con uno más corto." |
| `UnsupportedLinkError` | "No pudimos usar este link. Tiene que ser el link de un solo video público de YouTube, Vimeo, Twitch o Google Drive: no una lista, un canal ni una transmisión en vivo." |
| `LinkTooLongError` | "El video del link dura más de lo que permite tu plan. Probá con uno más corto o cambiá de plan." |
| `LinkTooLongForAppError` | "El video del link dura más de 3 horas, el máximo que acepta OneCreator. Probá con uno más corto." Pasa con cualquier plan, y el proyecto no se re-despacha (409 `duration_app`): se crea otro. |
| `LinkTooLargeError` | "El video del link pesa más de lo que podemos descargar. Probá con una versión más liviana o subí el archivo." |
| `ModerationBlockedError` (la moderación no se pudo usar: key inválida o sin cuota; no es por el contenido), `ModerationUnavailableError`, `AIAuthenticationError` y cualquier otro | "Algo falló de nuestro lado. Ya te devolvimos los tokens; podés intentarlo de nuevo." |

Errores al subir el archivo. `InvalidUploadError.code` llega en la respuesta 400 y se muestra junto al campo del archivo:

| Código | Mensaje |
|---|---|
| `not_a_video` | "Este archivo no es un video." |
| `unreadable`, `no_duration`, `no_video_stream` | "No pudimos leer el video. Probá exportarlo de nuevo en MP4." |
| `too_long` | "El video dura más de lo que permite tu plan (máx. X min)." El tope del sistema es `AI_UPLOAD_MAX_DURATION_SECONDS` (3 h); el del plan lo controla el precio (403). |
| `too_large` | "La resolución del video es mayor a 4096 px. Exportalo en 4K o menos y volvé a subirlo." |
| `too_small` | "La resolución del video es muy baja (mínimo 240 px). Probá con una versión de mejor calidad." |
| `file_too_large` (413) | "El archivo pesa más de 2 GB." con "Exportalo con menos peso y volvé a subirlo." El navegador lo revisa antes de subir, con el tope de `GET /pricing/` (`upload_max_size_bytes`, el setting `MAX_UPLOAD_BYTES`). Si igual llega el 413 (del backend, con `limit_bytes`, o del proxy, sin cuerpo), se muestra igual junto al archivo. |

Otras respuestas:

- **Una escritura sin respuesta de la API:** crear un proyecto, aprobar, renderizar, reintentar o cambiar de plan pueden haberse hecho aunque la respuesta no llegue. Pasa cuando vence el tiempo de espera, o cuando un proxy contesta 502, 503 o 504 en lugar de la API (la respuesta no trae `error`, `detail` ni `code`). La web no dice "probá de nuevo": dice "No recibimos la respuesta. Puede que se haya hecho igual: revisá antes de probar de nuevo." y vuelve a leer lo que está en pantalla. Al crear un proyecto dice "No recibimos la respuesta. Puede que el proyecto se haya creado: revisá tus proyectos antes de probar de nuevo." Un 502 o 503 que sí contesta la API (con `error` o `code`) es una negativa: no se hizo nada. El 503 de mantenimiento (solo `detail`) lleva a la página de mantenimiento y tampoco hizo nada.
- **402 Pago requerido:** abre el diálogo de [saldo insuficiente](#d2-saldo-insuficiente).
- **403 por plan:** abre el diálogo de [límite del plan](#d3-límite-del-plan).

---

## 5. Pantallas

### A. Acceso (público)

#### A1. Iniciar sesión — `/login`
- **Para qué:** entrar con email y contraseña.
- **Qué muestra:** email, contraseña, "¿Olvidaste tu contraseña?" y "Crear cuenta".
  - El login social (Google) queda fuera del MVP.
- **Estados:**
  - Credenciales incorrectas: "El email o la contraseña no coinciden", sin decir cuál de los dos falló.
  - Cuenta sin verificar: lleva a A3.
- **Móvil:** igual, en una sola columna.
- **API:** ✅ `POST /api/token/` y `/api/token/refresh/` (JWT).
  - El token de acceso se renueva solo.
  - Si falla la renovación, se abre el diálogo de [sesión vencida](#d9-sesión-vencida).

#### A2. Crear cuenta — `/registro`
- **Qué pide:** nombre, email, contraseña y un tilde de términos (`terms_accepted_at`).
- **Después:** pasa a A3.
- **API:** ✅ `POST /api/v1/auth/register/`. Crea la cuenta sin verificar, su workspace en plan Gratis, y manda el link de A3.

#### A3. Verificar email — `/verificar`
- **Qué muestra:** "Te mandamos un link a tu email", con la opción **Reenviar** (disponible cada 60 s).
- **Al abrir el link:** la cuenta queda verificada (`is_email_verified`) y entra a la Bienvenida.
- **Link:** `/verificar#token=…`. El token va en el fragmento y la pantalla lo saca de la barra de direcciones: no queda en logs ni en el historial. Un link enviado antes, con `?token=…`, sirve hasta que vence.
- **API:** ✅ `POST /api/v1/auth/verify-email/` (verifica e inicia la sesión en el navegador donde se creó la cuenta; en otro pide iniciar sesión y volver a abrir el link) y `POST /api/v1/auth/verify-email/resend/` (responde igual exista o no la cuenta).

#### A4. Recuperar contraseña — `/recuperar`
- **Paso 1:** pedir el email.
  - Siempre responde "Si el email existe, te mandamos un link", aunque no exista.
- **Paso 2:** desde el link, elegir una contraseña nueva.
- **API:** ✅ `POST /api/v1/auth/password-reset/` y `POST /api/v1/auth/password-reset/confirm/`. Guardar cierra todas las sesiones de la cuenta.

#### A5. Aceptar invitación — `/invitacion#token=…`
- **Qué muestra:** "Juan te invitó a *Estudio Norte* como Editor".
- **Si no tiene cuenta:** crea la cuenta ahí mismo.
- **Si tiene cuenta:** inicia sesión.
- **Estados:** la invitación no existe o ya no sirve (vencida, ya usada o cancelada: una sola pantalla, porque la API responde lo mismo para todas); sesión de otra cuenta.
- **Link:** `/invitacion#token=…`. El token va en el fragmento y la pantalla lo saca de la barra de direcciones: no queda en logs ni en el historial.
- **API:** ✅ `POST /api/v1/invitations/preview/` y `POST /api/v1/invitations/accept/`, con el token en el cuerpo. La invitación es del email invitado: solo la acepta su cuenta, o la cuenta que se crea ahí con ese email.

#### A6. Precios — `/precios`
- **Para qué:** comparar planes antes y después de registrarse. Es la misma pantalla que Uso › Planes, sin la barra de la app.
- **Qué muestra:**
  - Una tarjeta por plan con los campos de la tabla 1.6.
  - Un ejemplo de costo: "Un video de 30 min a 720p ≈ 900 tokens".
- **API:** ✅ `GET /api/v1/plans/`.

### B. Inicio

#### B1. Bienvenida (primera vez) — `/bienvenida`
- **Para qué:** dejar todo listo para el primer video en menos de un minuto.
- **Pasos (se pueden saltear):**
  1. Nombre del workspace.
  2. "¿Para qué lo vas a usar?" (podcast, gaming, educación, otro): define el estilo sugerido del primer proyecto.
  3. Ir a Nuevo proyecto.
- **Después:** hay una **lista de primeros pasos** en Proyectos, que se puede cerrar:
  - Subir tu primer video.
  - Crear tu brand kit, con "Tus colores y tu tipografía en los subtítulos, y tu logo sobre cada clip." (la regla de [F. Brand kits](#f-brand-kits)).
  - Conectar una red.
  - Invitar a alguien.
  - Al cerrarla o completarla se marca `tour_completed`.
- **API:** ✅ `GET/PATCH /api/v1/me/` lee y guarda el perfil, el tour y el uso elegido.

#### B2. Proyectos — `/proyectos`
- **Para qué:** ver todo lo que pasa en el workspace y entrar a cada proyecto.
- **Qué muestra:** una **lista** de proyectos (la vista principal), con:
  - Miniatura, título, estado (sección 3), origen (archivo o link), duración, cantidad de clips, quién lo creó y fecha relativa.
  - Arriba: buscador, filtro por estado (Todos, En proceso, Para revisar, Listos, Con error) y orden (recientes).
  - De a 25 por página. El servidor pagina, filtra, busca y ordena; cada filtro muestra cuántos proyectos tiene con la búsqueda actual.
  - Un proyecto en cola o en proceso muestra cuánto falta para revisar ("≈ 9 min") cuando hay un estimado.
  - La página, el filtro, el orden y la búsqueda van en la URL (`?estado=&orden=&pagina=&buscar=`), cada uno solo cuando no es el valor por defecto: una recarga o un link muestran la misma lista. Una página de la URL que no existe vuelve a la primera en un solo paso.
- **Vista de grilla:** existe como alternativa y se recuerda por usuario en el navegador.
- **Acciones por fila:** abrir, renombrar, borrar (según rol).
- **Estados:**
  - **Vacío:** "Todavía no hay proyectos" con el botón **Subí tu primer video**, más tres ejemplos de qué se puede pedir con IA.
  - Los proyectos en proceso se actualizan cada 5 s.
- **Móvil:** tarjetas apiladas; filtros en un menú.
- **API:**
  - ✅ `GET /api/v1/projects/`: páginas de 25 (`page`, `page_size` hasta 100), del más nuevo al más viejo.
  - ✅ `status_group` filtra por estado (`in_progress`, `to_review`, `ready`, `failed`), `search` busca en el título sin distinguir mayúsculas y `ordering` cambia el orden.
  - ✅ `status_counts` trae cuántos proyectos hay en cada filtro con la misma búsqueda.
  - ✅ Cada fila es el proyecto sin la transcripción ni el registro de la selección, que solo van en `GET /api/v1/projects/:id/`.

### C. Crear

#### C1. Nuevo proyecto — `/proyectos/nuevo`
- **Para qué:** crear un proyecto en una sola pantalla, sin asistente de varios pasos.
- **Disposición:** la configuración ocupa la columna izquierda. A la derecha hay un **resumen fijo** con el costo estimado y el botón **Crear proyecto**.
- **Secciones:**
  1. **Origen** (pestañas):
     - **Subir archivo:** arrastrar y soltar, o elegir. Valida tipo, tamaño y duración en el navegador antes de subir.
     - **Pegar link:** YouTube, Vimeo y otros sitios públicos.
     - **Describir con IA:** un campo de texto ("Sacá 5 clips de 30 s de las partes más graciosas, subtítulos grandes amarillos"), junto con el archivo o el link.
       - Envía a `from-prompt`. La configuración que entienda la IA se muestra después, en el proyecto.
  2. **Qué querés hacer:**
     - **Sacar clips** (`project_type=repurpose`, por defecto).
     - **Editar el video completo** (`single_edit`). Solo con un archivo subido de hasta 10 min. Si el origen es un link, la opción se muestra deshabilitada con "Para editar el video completo, subí el archivo". Si el archivo es más largo, con "Para editar el video completo, el video puede durar hasta 10 min".
  3. **Formato:**
     - Formato de salida: 9:16 (por defecto), 1:1 o 16:9.
     - Resolución: 720p por defecto, 1080p y 4K según el plan.
  4. **Clips** (solo en "Sacar clips"):
     - Cantidad máxima: 1–20, por defecto 8.
     - "Duración de los clips": Automática (aprox. 15–60 s: es el rango propio del backend, y la web lo dice con «aprox.»; por defecto) / Cortos 15–30 s / Medios 30–60 s / Largos 60–90 s. Solo se muestra si `GET /api/v1/pricing/` trae `clip_length_enabled: true` (setting `AI_SELECTION_V2_ENABLED` del backend, apagado por defecto); si no, tampoco se manda `clip_length`. Debajo dice entre cuántos segundos va a durar cada clip y cuánto puede costar como mucho el render (cantidad máxima × segundos máximos × tokens por segundo de clip), y que el precio exacto se ve en la revisión. No cambia el costo estimado de la creación.
     - "¿Qué buscás?": criterio opcional, hasta el máximo de caracteres.
     - Nivel de IA: Rápido o Inteligente.
  5. **Estilo:**
     - Estilo de edición, con tarjetas con ejemplo: Dinámico, Minimalista, Vlog, Hormozi.
     - Layout (Llenar, Ajustar, Fondo desenfocado, Dividido, PiP, Versus, Quien habla, Reacción, Cinemático, Podcast, Trending). Cada uno con un dibujo esquemático.
     - Con Trending se abren debajo el color del borde (cuatro colores) y un texto opcional arriba del video (hasta 60 caracteres; los emojis no se dibujan).
     - Brand kit: el marcado como default viene preseleccionado. No cambia el costo. Debajo, el aviso del brand kit: "El brand kit aplica la fuente, los colores de los subtítulos y el logo a los clips. La intro y el outro todavía no.", y la regla del color: "Con un kit, los subtítulos usan su color de texto mientras dejes el amarillo por defecto; si elegís otro color, gana el tuyo." (ver [F. Brand kits](#f-brand-kits)).
  6. **Subtítulos:** activados, tamaño, posición, color, palabras por línea. Se ve una muestra en vivo sobre un fotograma.
     - La API también acepta `subtitle_with_emojis`, pero no está en el MVP: no se muestra y el render no lo usa.
  7. **Inteligencia:**
     - Seguir caras. Con el layout Quien habla se muestra prendido y deshabilitado: ese layout siempre sigue caras para saber quién habla.
     - Quitar silencios.
     - SEO (+5 tokens, según el plan).
     - "Renderizar sin revisar" (`auto_render_bypass`), apagado por defecto. Al apagarlo, el proyecto se detiene en la revisión. Prendido, cuando los clips están elegidos se reserva su render (mismo precio que aprobarlos) y se cobra solo lo que se entregó. Si no alcanza el saldo (`metadata.auto_render_skipped=insufficient_funds`) o supera el plan (`plan_limit`), el proyecto se detiene en la revisión con un aviso que dice por qué: "No alcanzó el saldo para renderizar sin revisar" o "Tu plan no permite renderizar estos clips sin revisar", y "Revisá y aprobá los clips que quieras".
- **Opciones avanzadas:** posición del gameplay y cámara manual van en un bloque "Avanzado" cerrado por defecto. Se ve con los layouts que tienen una cámara: Dividido, Reacción, PiP, Versus y Podcast.
  - **Dividido:** posición del gameplay (izquierda, centro, derecha), lado de la cámara (izquierda, centro = todo el cuadro, derecha) y cámara manual (centro x/y y zoom). La cámara manual reemplaza al lado elegido y a Seguir caras.
  - **Versus:** solo la cámara manual, que encuadra igual a las dos personas (una por mitad). La posición del gameplay y el lado de la cámara no se muestran.
  - **Reacción:** lo mismo que Dividido (el contenido arriba y la cara abajo, mitad y mitad).
  - **PiP:** esquina de la cámara (abajo a la derecha por defecto), lado de la cámara y cámara manual.
  - **Podcast:** lo mismo que Versus; con Seguir caras, cada mitad sigue a su persona por separado.
  - La cámara manual está apagada mientras tenga sus valores por defecto (x 0,5, y 0,2, zoom 1). Zoom 1 es el encuadre automático sin Seguir caras: sin Seguir caras, prender la cámara manual mueve el encuadre sin alejarlo; con Seguir caras, el zoom 1 es el del encuadre sin caras y puede verse más abierto o más cerrado. El zoom va de 1 a 4.
  - Versus en 1:1 y 16:9: cada mitad conserva al menos el 60 % de su alto y queda negro a los costados del panel. El dibujo esquemático lo muestra así.
- **Resumen (derecha):**
  - Duración, resolución, extras, plan (con marca de agua o sin ella), costo estimado y saldo después.
  - Si no alcanza, el botón cambia a **Comprar tokens**.
- **Subida:**
  - Al tocar Crear se muestra una barra de progreso con porcentaje, velocidad y **Cancelar**.
  - Si se cierra la pestaña durante la subida, el navegador pide confirmación.
  - Al terminar, se abre la pantalla del proyecto.
- **Recordar:** la última configuración usada se guarda en el navegador y se propone la próxima vez.
- **Estados:**
  - Errores del archivo en el campo (sección 4).
  - 402 abre [saldo insuficiente](#d2-saldo-insuficiente) y 403 abre [límite del plan](#d3-límite-del-plan).
  - Prompt vacío: "Contanos qué querés".
- **Móvil:** una columna; el resumen y el botón quedan fijos abajo.
- **API:**
  - ✅ `POST /api/v1/projects/` (multipart) y `POST /api/v1/projects/from-prompt/`.
  - ✅ el campo `render_resolution` (720p, 1080p o 4K) se cobra y se compara con el plan; sin él, el proyecto se cobra y se renderiza en 720p.
  - ✅ tope de peso del archivo: `MAX_UPLOAD_BYTES` (2 GB), que `GET /api/v1/pricing/` da como `upload_max_size_bytes`. Más pesado es un 413 `file_too_large` con `limit_bytes`: el backend lo responde antes de leer el cuerpo (por el `Content-Length`) o al validar el archivo, siempre antes de reservar tokens.
  - ✅ `project_type` (`repurpose` o `single_edit`). `single_edit` solo acepta un archivo de hasta 10 min (`AI_SINGLE_EDIT_MAX_DURATION_SECONDS`); con un link o un archivo más largo da 400. No cambia después de crear.
  - ✅ `speaker_tracking=true` sin layout crea el proyecto con Quien habla (`render_layout=active`).
  - ✅ `GET /api/v1/pricing/` da los valores de la fórmula y los topes de subida, y `POST /api/v1/pricing/estimate/` el costo y el tiempo estimado de un proyecto nuevo.
  - ✅ `POST /api/v1/projects/probe-link/` reconoce el link antes de crear (sitio, título y duración) y responde 400 `duration_app` si pasa las 3 h que procesa la app, con cualquier plan (también Gratis: ahí no se sugiere otro plan), o 403 `duration` si no las pasa pero supera el plan. Crear no pasa por el probe, pero la descarga aplica el mismo límite: un video más largo hace fallar el proyecto (`LinkTooLongError`, o `LinkTooLongForAppError` si pasa las 3 h que procesa la app con cualquier plan) y se devuelve la reserva.
  - ✅ solo se aceptan links de un video de YouTube, Vimeo, Twitch o Google Drive (hosts exactos, sin listas, canales ni vivos), nunca una IP ni una dirección interna.

### D. Proyecto

#### D1. Proyecto — `/proyectos/:id`
- **Para qué:** seguir el proceso y llegar a los resultados.
- **Encabezado:**
  - Título (editable), estado y origen.
  - Duración, creado por, fecha y costo (reservado, cobrado o devuelto).
  - Acciones: **Revisar clips**, **Ver clips** o **Ver resultado** según el estado, y un menú con Renombrar, Duplicar configuración y Borrar.
  - Mientras renderiza se suma **Detener render**. Si no hay nada que pueda detener, se ve deshabilitado con el motivo (ver [Detener render](#detener-render)).
- **Pestañas:**
  - **Resumen:** una línea de tiempo del proceso, al estilo de un deploy.
    - Una fila por etapa (Preparar, Transcribir, Revisar contenido, Elegir clips, Renderizar), cada una con su estado, tiempo y duración.
    - Si está en espera por demanda, se ve en ámbar con el texto de la sección 3.
    - Debajo, la **configuración aplicada**. Si vino de un prompt, se muestran el prompt, lo que se aplicó y lo que no se pudo aplicar y por qué (`metadata.pte`).
    - En la configuración, el brand kit lleva el aviso de qué aplica a los clips y **Cambiar**: un diálogo que lo guarda gratis, sin el diálogo de costo, y dice que cambiarlo cambia el video ("Guardarlo es gratis. Cambiar el brand kit cambia el video: los clips que ya tenés lo toman cuando los volvés a renderizar, con el costo de ese render."). Mientras el proyecto renderiza el kit espera, como el resto del estilo: el diálogo muestra el error del servidor. Si los clips entregados no tienen el estilo guardado (`render_outdated`), el aviso suma: "Los clips todavía no tienen el estilo guardado del proyecto (el brand kit incluido). Volvé a renderizarlos para aplicarlo."
  - **Clips:** la pantalla D3, embebida.
  - **Transcripción:** texto completo con marcas de tiempo, buscable y descargable (.txt y .srt).
  - **Actividad:** quién hizo qué y movimientos de tokens del proyecto.
- **Estados:**
  - En proceso, en espera, para revisar, listo, parcial y error (sección 3).
  - **Error:** en lugar de la línea de tiempo se ve primero una caja roja con el mensaje y la devolución. La línea de tiempo queda debajo, con la etapa que falló marcada.
- **Móvil:** las pestañas pasan a un selector y la línea de tiempo queda vertical.
- **API:**
  - ✅ `GET /api/v1/projects/:id/`, que incluye `pipeline_stage`, `pipeline_stage_status`, `pipeline_error_code` y `metadata`.
  - ✅ `PATCH /api/v1/projects/:id/` con `brand_kit` guarda el kit gratis: no renderiza ni reserva. Si el kit cambia lo que se ve, los clips entregados quedan con `style_outdated` hasta renderizarlos. Mientras el proyecto renderiza es 409. Solo un kit del mismo workspace (400 si no), como al crear.
  - ✅ `GET /api/v1/projects/:id/activity/`: la pestaña Actividad, armada con lo guardado (creación, prompt, revisión, aprobación, reservas, cobros, devoluciones, fin del render, falla y publicaciones). No trae renombres ni ediciones o reintentos de clips: no se guardan.
  - ✅ `POST /api/v1/projects/:id/render/stop/` detiene el render: responde cuántos clips detuvo, cuántos siguen terminando y los tokens devueltos o por devolver. 409 `not_rendering` si ya había terminado y 409 `whole_video_first_render` en el primer render de un video completo.
  - ✅ tiempos por etapa (`stage_timings`), tiempo estimado (`eta_seconds`) y reintentos (`retry`).
  - ✅ el costo del proyecto llega en `cost` (reservado, cobrado o devuelto) y cada reserva queda vinculada a su proyecto.
  - ⚠️ una reserva devuelta queda como `SPEND` + `FAILED` y se muestra "Devuelto" (G2); nada escribe todavía una transacción `REFUND`.

#### D2. Revisión de clips — `/proyectos/:id/revision`
- **Para qué:** elegir y ajustar los clips antes de pagar el render. Es la pantalla más importante del producto.
- **Disposición (escritorio):** tres zonas.
  - **Izquierda: lista de clips sugeridos**, ordenada por puntaje. Cada clip muestra:
    - Título.
    - Puntaje de viralidad (0–100) con una barra.
    - Inicio–fin y duración.
    - Por qué lo eligió la IA (`ai_reasoning`, desplegable).
    - Si el clip trae `selection_rubric` (selección v2 del backend), el mismo desplegable suma "Puntaje por criterio": Gancho, Se entiende solo, Cierre, Emoción o novedad y Para compartir, cada uno de 0 a 3 con su motivo, y el total sobre 15. Si la selección movió el inicio del clip a su gancho (`hook_moved_from` en la rúbrica), suma la línea "Inicio movido al gancho (antes 01:52)". Sin rúbrica no cambia nada.
    - Un tilde para incluirlo.
  - **Centro: reproductor** del video original (proxy). Muestra el clip seleccionado con su recorte en el formato elegido y una línea de tiempo con todos los clips marcados.
  - **Derecha: transcripción** sincronizada.
    - Al seleccionar palabras se puede **crear un clip nuevo** o **ajustar** el inicio y el fin del clip actual.
    - Los bordes se ajustan a palabras completas.
- **Acciones:**
  - Incluir o excluir clips.
  - Ajustar bordes arrastrando en la línea de tiempo o con `I` y `O`.
  - Renombrar.
  - Agregar un clip desde la transcripción.
  - **Renderizar N clips**, que abre [confirmar costo](#d1-confirmar-costo).
- **Barra inferior fija:** "6 clips seleccionados · 4:12 en total · 126 tokens" y el botón **Renderizar**.
- **Estados:**
  - Sin sugerencias (no debería pasar: el pipeline falla con `AIEmptySelectionError`). Por las dudas se muestra "Elegí momentos desde la transcripción".
  - Proyecto que ya no está en revisión: lleva a Clips.
- **Móvil:**
  - Reproductor arriba y lista de clips debajo; la transcripción queda en otra pestaña.
  - Los bordes se ajustan con botones de ±0,5 s.
- **API:**
  - ✅ `GET paper-edit-data`: proxy, transcripción, sugerencias y metadata.
  - ✅ `POST approve-paper-edit`: segmentos aprobados (`start`, `end`, `title` y `clip_id` opcionales). Reserva el render y responde 402 si no hay saldo.
    - Cada segmento es un clip: con el `clip_id` de un sugerido lo actualiza, sin él crea uno nuevo. Los sugeridos que no se aprobaron se borran.
    - La reserva se cobra por los segundos de los clips que salen bien y se devuelve el resto (ver la [documentación de IA](../ia/02-pipeline-de-ingesta.md#aprobación-de-la-revisión-approve-paper-edit)).

#### D3. Clips — `/proyectos/:id/clips`
- **Para qué:** ver, descargar y publicar los resultados.
- **Qué muestra:** una grilla de tarjetas verticales. Cada una tiene:
  - Video con reproducción al pasar el mouse.
  - Título, duración, puntaje y estado (Renderizando, Listo, Publicado, Error).
  - Redes donde está publicado o programado.
- **Acciones por clip:**
  - **Ver** (solo clips renderizados; al tocar la miniatura y, en el teléfono, en la hoja de acciones): abre el archivo ya renderizado en grande y con sonido, en un diálogo "Clip: <título>". Es gratis y no pide ningún render. El tamaño sale de la proporción: un clip vertical ocupa hasta el 80 % del alto de la ventana y uno horizontal hasta el 90 % del ancho, sin salirse de la ventana; en el teléfono el diálogo ocupa toda la pantalla. Tiene **Pantalla completa**, **Descargar** y **Publicar**. Si el enlace del video venció, la app lee el proyecto de nuevo una vez para renovarlo; si tampoco anda, muestra "No pudimos reproducir el clip" con **Reintentar**.
  - **Descargar**.
  - **Publicar** (abre el panel E1).
  - **Editar** (D4).
  - Copiar link.
  - Borrar.
  - Los clips sin renderizar tienen **Vista previa** (gratis, 360p), que se ve igual de grande y con **Pantalla completa**.
- **Acciones generales:** **Descargar todo** (.zip) y **Publicar varios** (selección múltiple).
- **Estados:**
  - Renderizando: una tarjeta con esqueleto y "Renderizando…".
  - Error: una tarjeta neutra con **Reintentar** ("No se pudo generar y no se cobró. Reintentar cuesta tokens."). Reintentar es pago: cuando el clip falló se devolvió su parte del render, así que el reintento reserva de nuevo el render de ese clip y el clip se paga una vez en total. Como toda acción paga, primero muestra el diálogo de confirmar costo; sin saldo abre "No te alcanza el saldo". Mientras ese render está en curso el proyecto queda en `rendering` y no se puede empezar otro render pago del mismo proyecto: **Reintentar** queda deshabilitado con "Esperá a que terminen los clips que se están renderizando".
  - Render detenido: un clip en cola que se detuvo con **Detener render** y nunca se había renderizado queda en Error, con **Reintentar**. Uno que ya tenía un render vuelve a ese archivo.
- **Móvil:** dos columnas; las acciones se abren en una hoja inferior.
- **API:**
  - ✅ los clips llegan dentro del proyecto: uno por segmento aprobado en D2, cada uno con su estado (`draft` mientras espera su render, `rendering`, `completed` o `failed`). El proyecto termina `completed`, o `partial` si algún clip falló.
  - ✅ `GET /api/v1/clips/:id/download/`: link firmado y temporal que guarda el clip como archivo.
  - ✅ `POST /api/v1/clips/:id/retry/`: reintenta el render de un clip que falló y reserva su costo. Responde el clip más `final_cost` y `transaction_id`; 402 sin saldo y 409 si el clip no está en error o el proyecto ya está renderizando o procesando.
  - ✅ `POST /api/v1/projects/:id/clips/download/`: .zip de los clips listos, con tope de 1 GB y 50 clips.

#### D4. Editor de clip — `/proyectos/:id/clips/:clipId`
- **Decisión del MVP:** el editor cambia **recorte y título** del clip y vuelve a renderizar con la configuración del proyecto.
  - El formato y el estilo son del proyecto y aplican a todos sus clips. El editor los muestra, con el botón **Cambiar formato y estilo**, que abre [Renderizar todo de nuevo](#renderizar-de-nuevo-con-otro-formato-y-estilo) (con costo).
  - **Cambiar formato y estilo** se ve deshabilitado con el motivo cuando no puede abrirse: el rol no alcanza, el proyecto o el clip se están renderizando, "Todavía no hay clips renderizados para cambiarles el formato.", "Guardá o descartá el recorte antes de cambiar el formato", o hay publicaciones programadas de un clip.
  - El brand kit se aplica en el render (fuente, colores de los subtítulos y logo). Se guarda gratis en el proyecto (Resumen y Resultado); los clips lo toman al renderizar de nuevo. El editor lo muestra con "Aplica la fuente, los colores de los subtítulos y el logo."
  - El estilo por clip y las capas (texto, imagen, música) quedan para después del MVP. El modelo `ClipLayer` ya existe.
- **Qué muestra:**
  - Reproductor del clip en su formato, con **Pantalla completa**. Muestra el render actual; con una vista previa lista se elige entre "Render actual" y "Vista previa".
  - **Vista previa gratis** (360p) del recorte guardado. Un video completo no tiene vista previa.
  - El estilo del proyecto: formato y resolución, estilo, layout, Seguir caras, subtítulos, Quitar silencios y brand kit.
  - Línea de tiempo con forma de onda y bordes arrastrables.
  - Transcripción del tramo.
  - Título.
- **Acciones:** **Guardar y renderizar** (muestra el costo), **Guardar título** cuando solo cambió el título, Descartar cambios y Descargar (el render actual, sin los cambios).
- **Estados:**
  - Mientras el proyecto renderiza no se cambia el recorte ("El proyecto se está renderizando: esperá a que termine para cambiarlo."); el título sí.
  - Un clip con publicaciones programadas o en curso no cambia su recorte hasta que se cancelan o salen.
  - Si el enlace del render venció, la app lo renueva una vez; si tampoco anda, muestra "No pudimos reproducir el render" con **Reintentar**.
  - Lector: modo lectura, puede reproducir y descargar.
- **Móvil:** versión simplificada, con el recorte por botones (±0,5 s) y el aviso de la sección 1.9.
- **API:**
  - ✅ `GET/PATCH /api/v1/clips/:id/` lee el clip y guarda el título y el recorte.
  - ✅ `POST /api/v1/clips/:id/render/` lo vuelve a renderizar, con su costo.
  - ✅ `POST/GET /api/v1/clips/:id/preview/` da la vista previa gratis en 360p (PTE-03). Está dentro del MVP.

#### D5. Resultado de "Editar el video completo" — `/proyectos/:id/resultado`
- **Para qué:** ver y usar el video que devuelve un proyecto de tipo "Editar el video completo" (`project_type=single_edit`).
- **Cómo funciona:**
  - El usuario sube un video corto (hasta la duración que permite su plan). OneCreator lo edita entero (formato, encuadre, subtítulos y estilo) y devuelve **un solo video**. El brand kit del proyecto se aplica al video: su fuente y sus colores en los subtítulos, y su logo.
  - **No hay revisión:** no hay nada que elegir.
  - La segunda pestaña del proyecto es **Resultado** en lugar de Clips.
- **Qué muestra:**
  - La cabecera de proyecto de siempre.
  - Un reproductor grande en el formato de salida.
  - Un panel con duración, formato, resolución, estilo, brand kit y subtítulos. El brand kit lleva **Cambiar** (guardarlo es gratis, como en D1) y el aviso "El brand kit aplica la fuente, los colores de los subtítulos y el logo a los clips. La intro y el outro todavía no."
- **Acciones:**
  - **Descargar** (principal).
  - **Publicar** (panel E1).
  - **Ajustar recorte** (como D4).
  - "Volver a renderizar con otro estilo", con su costo: abre [Renderizar de nuevo](#renderizar-de-nuevo-con-otro-formato-y-estilo), donde se eligen el formato, el estilo, el layout y los subtítulos. No elige el brand kit, y dice que lo aplica: "Este render aplica el brand kit del proyecto: la fuente, los colores de los subtítulos y el logo. Si cambiaste el kit, los clips lo toman acá."
  - **Detener render**, en la cabecera, solo cuando el video se renderiza de nuevo: el primer render no se puede detener, porque ya está pago con la creación del proyecto.
- **API:**
  - ✅ el pipeline crea un solo clip con el video entero y lo renderiza sin revisión. El resultado es ese clip (`clips[0]`).
  - ✅ se cobra cuando el video se entrega; si el render falla (proyecto `partial`), se devuelve.
  - ✅ un video sin voz (música, gameplay) se edita igual, sin subtítulos.
  - ✅ el archivo no se puede cambiar después de crear (400) y no hay vista previa (409): el render real sale enseguida.
  - ✅ solo se crea con archivo: por link, `POST /api/v1/projects/` da 400 en `project_type`.
  - ✅ `POST /api/v1/projects/:id/rerender/` vuelve a renderizar los clips con otro formato y estilo (`aspect_ratio`, `editing_style`, `render_layout` con sus opciones, `use_facetracking`, `remove_silences` y los subtítulos). La resolución no cambia. Un kit con otra fuente, otros colores de subtítulos u otro logo es un cambio de estilo: se renderiza y se cobra como cualquier otro, al mismo precio. Un pedido que solo trae un kit que dibuja lo mismo es 400 `brand_kit_not_rendered` y no reserva nada.
  - ✅ el proyecto trae `rerender` (`clip_ids` y `seconds`): qué clips renderizaría ahora y cuántos segundos suman. La web estima el costo con eso.

### E. Publicar

#### E1. Publicar (panel lateral sobre Clips)
- **Para qué:** publicar uno o varios clips en una o varias redes, ahora o programado.
- **Qué muestra:**
  1. **Redes:** TikTok, Instagram Reels y YouTube Shorts, según las cuentas conectadas.
     - Una red sin cuenta muestra **Conectar** (abre [conectar red](#d6-conectar-red-social)), o el candado si el plan no incluye conectar redes (`allow_social_accounts`).
     - Sin crossposting en el plan, se puede elegir una sola.
  2. **Texto por red:**
     - Caption y hashtags, con contador de caracteres según el límite de cada red.
     - Si el proyecto pidió SEO, vienen precargados (`generated_caption` y `generated_hashtags`), marcados como "Sugerido por IA", y son editables.
     - Mientras se genera el SEO: el aviso "Generando texto…", con el caption y los hashtags ya editables. Lo que la persona escribe queda aunque el texto de la IA llegue después (puede tardar un minuto), y sale como la pantalla lo muestra: una parte que dejó vacía no se completa con la de la IA (`replaces_ai_text`). Si no escribe nada, o escribe y lo borra, el texto se completa solo.
  3. **Cuándo:**
     - **Ahora** o **Programar** (fecha y hora). Programar requiere `allow_scheduling`.
     - Se muestra la zona horaria.
  4. **Requisitos de TikTok (obligatorios, TikTok los audita para publicar directo):**
     - Nombre de la cuenta destino visible.
     - Privacidad en un desplegable **sin valor por defecto**, con las opciones que permite la cuenta.
     - "Permitir comentarios, dúos y stitch" **desmarcados** por defecto, y deshabilitados si la cuenta los tiene apagados.
     - Divulgación de contenido comercial: "Tu marca" o "Contenido de marca".
     - El texto "Al publicar, aceptás la confirmación de uso de música de TikTok".
     - Vista previa del clip.
     - El botón Publicar queda deshabilitado hasta elegir la privacidad.
  5. **Chequeo por red:** una lista corta de lo que cumple el clip para cada red (formato, duración máxima, texto dentro del límite).
     - **Formato por red:** TikTok e Instagram Reels aceptan 9:16, 1:1 y 16:9; YouTube Shorts, 9:16 y 1:1 (un video horizontal no es un Short). La lista la da la API (`limits.aspect_ratios`), con el recomendado primero.
     - Un formato que la red acepta pero no recomienda no bloquea: se avisa ("formato 16:9 (TikTok recomienda 9:16: en horizontal se ve con bandas)"). Uno que no acepta sí: "el clip está en 16:9 y YouTube Shorts pide 9:16 o 1:1".
     - Duración máxima: TikTok 10 min, Instagram Reels 15 min y YouTube Shorts 3 min.
- **Botón:** **Publicar** o **Programar**. Al terminar se ve un toast y el clip muestra la red como "Programado" o "Publicando".
  - Mientras se arma el texto sugerido de un clip que está a la vista, el botón espera con "Preparando el texto sugerido…": no se manda nada todavía.
  - Lo que sale es lo que la pantalla mostró. Si el texto sugerido llega justo al tocar el botón, no se publica: aparece "Llegó el texto sugerido: revisalo y tocá Publicar de nuevo." (o "Programar").
  - Si el texto con IA falló y no hay otro, pregunta antes: "¿Publicar sin texto?" (o "¿Programar sin texto?"), con **Publicar sin texto** y **Escribir el texto**. Vale para un clip y para varios.
- **Estados:** cuenta desconectada o vencida (pedir reconectar), texto por encima del límite, formato que la red no acepta y clip sin renderizar.
- **Móvil:** el panel ocupa toda la pantalla.
- **API:**
  - ✅ `POST /api/v1/scheduled-posts/` (con `draft: true` para el borrador que trae el texto con IA) y `POST /api/v1/scheduled-posts/bulk/` (todo o nada, hasta 60). Aceptan `Idempotency-Key`. Ninguno llama a la red: "Publicar" deja el post `SCHEDULED` para ahora y el despachador lo encola enseguida después del pedido (si no, el beat, hasta 5 min).
  - ✅ `PATCH /api/v1/scheduled-posts/:id/` manda un borrador (`publish_at`: fecha o `null`) y `POST .../regenerate-seo/` pide otro texto (`seo_status: "pending"` con el texto anterior hasta que llega el nuevo).
  - ✅ El servidor aplica el plan: programar (`code: "scheduling"`) y una sola red por clip sin crossposting (`code: "crossposting"`).
  - ✅ El beat que despacha los programados (`dispatch-scheduled-posts`, cada 5 min).
  - ✅ conectar redes (hueco 10): `GET /api/v1/social-accounts/`, `POST .../connect/` y `DELETE .../:platform/`. Cada cuenta trae sus `limits` (largo del texto, hashtags, duración máxima y `aspect_ratios`). Publicar mira cada red con la última lectura del proveedor: desconectada o vencida responde 409 `account_not_connected` con la red en el mensaje.
  - ✅ el publicador manda lo que muestra la API (`caption` y `hashtags`, del usuario o de la IA) con las opciones de TikTok, guarda el link (`post_url`, nulo mientras TikTok procesa el video) y deja un código de error que la API traduce (`error_code`).
  - ✅ una publicación sin texto propio espera el texto con IA: queda `SCHEDULED` y sale cuando el texto se guarda. Si el texto falla o nunca llega, queda `FAILED`: nunca sale vacía. Mandarla sin texto a propósito es `allow_empty_text: true`; sin eso, 400 `post_text_missing`.
  - ✅ cuando el post existe, el SEO se genera solo (señal) y la publicación pasa por la capa de proveedores (hoy Ayrshare).

#### E2. Publicaciones — `/publicaciones`
- **Para qué:** ver todo lo publicado y lo que va a salir.
- **Vistas:**
  - **Calendario** (semana o mes, por defecto la semana), con cada publicación como una ficha con miniatura, red y hora.
  - **Lista**, con filtros por estado (Borrador, Programado, En cola, Publicando, Publicado, Error) y por red.
- **Detalle (panel lateral):**
  - Clip, red, texto, fecha y estado.
  - En una publicación de TikTok, lo que se eligió en el panel, con las mismas palabras: "Quién puede verlo" (Todos, Amigos, Seguidores o Solo yo), "Otros pueden" (Comentarios, Dúos, Stitch o "Nada") y, si se divulgó, "Contenido comercial".
  - Si falló, el error legible.
  - Si salió, el link al post. Mientras no lo hay, y durante las 48 h en que el backend lo busca: "El link aparece cuando la red lo confirma." (después no dice nada); en un video de TikTok con privacidad "Solo yo", "TikTok no da el link de un video privado: buscalo en tu perfil, en los videos privados."
  - Acciones: Editar y Reprogramar (solo antes de `QUEUED`), Cancelar, Reintentar (si falló).
  - El formulario de Editar tiene **Regenerar** si el proyecto pidió el texto con IA y el plan lo incluye: como en el panel, el texto nuevo reemplaza lo que había en el formulario. Si hay algo escrito sin guardar, pregunta antes ("¿Regenerar el texto?"), y si el pedido se rechaza lo escrito queda. Un texto que llega con el formulario abierto entra en lo que la persona no tocó.
- **Clips del proyecto (D3):** un clip publicado en una red y programado en otra muestra las dos marcas ("Publicado" y "Programado", cada una con su red y su hora) y cuenta en los dos filtros. Si la segunda ya está saliendo (en cola o publicándose), la marca dice "Publicando" y no muestra una hora.
- **Arrastrar en el calendario** para reprogramar.
- **Una falla que pudo haber salido** (la red no respondió a tiempo, `outcome_unknown`, o dice que ya tiene una publicación igual, `duplicate_content`):
  - El aviso de arriba dice "«Clip»: no sabemos si salió en TikTok", no "no salió".
  - En la lista, el detalle y el calendario su estado es **Sin confirmar**, no "Error": en el calendario la ficha y su ícono van en el color de aviso, no en rojo.
  - **Reintentar** pregunta antes, en el aviso, en la fila y en el detalle: "¿Reintentar esta publicación?" con "Puede que ya haya salido. Revisá TikTok antes: reintentar la publica de nuevo." y los botones **Volver** y **Reintentar igual**. Lo mismo para una publicación trabada en "Publicando".
  - **Cancelar** no dice que "no va a salir": dice "No sabemos si «Clip» salió en TikTok. Cancelarla la saca de OneCreator, pero no la borra de la red: fijate allá y, si salió, borrala desde TikTok."
- **Estados:** vacío ("Todavía no programaste nada" con el botón **Ir a mis clips**). Una página de la lista que ya no existe (`?pagina=` pasada del final) vuelve a la anterior, o a la primera si no se sabe cuántas hay.
- **Móvil:** solo la lista, agrupada por día.
- **API:**
  - ✅ `GET /api/v1/scheduled-posts/` (paginado, con filtros y `status_counts`) y `GET /api/v1/scheduled-posts/:id/`.
  - ✅ editar y reprogramar (`PATCH`, solo `DRAFT` y `SCHEDULED`), cancelar (`POST .../cancel/`, también en cola o fallida) y reintentar (`POST .../retry/`). Toman el lock del post: si el beat ya lo tomó responden 409 con `code`.
  - ✅ `error_message` traduce la falla; `error_log` no se muestra.
  - ✅ un post trabado en `PROCESSING` se reintenta o se cancela pasados 15 min desde su último intento, o 4 h si el worker espera un reintento (ver la [documentación de IA](../ia/05-seo-y-publicacion.md#flujo-la-api-de-publicaciones)). Pudo haber salido: la UI lo avisa, y cancelar no lo borra de la red.

### F. Brand kits

- **Regla del brand kit (hoy):** el render aplica lo básico del kit del proyecto: la fuente principal y los colores de los subtítulos (el de texto, mientras el proyecto deje el amarillo por defecto; el de fondo, como contorno) y el logo, chico, arriba a la derecha. La intro, el outro, el color de la palabra activa y la fuente secundaria se guardan y todavía no se aplican. En C1 el color de acento del kit se puede elegir como color de los subtítulos, y ese gana porque es un color elegido. Por eso:
  - Elegirlo al crear no cambia el costo. Guardarlo después en el proyecto es gratis; cambia el video, así que los clips ya entregados lo toman al renderizarlos de nuevo ("Renderizar todo de nuevo", con su costo de siempre).
  - Donde se elige o se muestra un kit (C1, D1, D4, D5, F1, F2 y los primeros pasos de B2) hay un aviso corto: "El brand kit aplica la fuente, los colores de los subtítulos y el logo a los clips. La intro y el outro todavía no."
  - Ningún texto promete que los clips salen con la marca. Aplicarlo en el render es el hueco 23.

#### F1. Brand kits — `/brand-kits`
- **Qué muestra:** tarjetas con los colores, el logo y el nombre de cada kit, y una marca "Por defecto". Arriba, el aviso del brand kit.
- **Acciones:** crear, duplicar, marcar como default y borrar.
- **Vacío:** "Creá tu brand kit con los colores, las fuentes y el logo de tu marca", con "Lo armás una vez y viene elegido en cada proyecto nuevo." y el aviso del brand kit.
- **API:** ✅ `GET/POST/PATCH/DELETE /api/v1/brand-kits/` y `POST /api/v1/brand-kits/:id/duplicate/` (copia el kit con sus archivos como «Copia de …», y desde la segunda «Copia 2 de …», «Copia 3 de …»; la copia nunca es default).

#### F2. Editar brand kit — `/brand-kits/:id`
- **Campos:**
  - Nombre y descripción.
  - 3 colores (principal, secundario, acento) con selector y valor hex.
  - Fuente principal y secundaria (subir .ttf/.otf, con muestra).
  - Logo de marca de agua (PNG, con posición de muestra).
  - Intro y outro (video corto, con reproductor).
  - Marcar como default.
- **A la derecha:** vista previa de un fotograma de clip con subtítulos y logo usando el kit. Es solo una muestra: arriba va el aviso del brand kit.
- **API:**
  - ✅ los campos existen.
  - ✅ un solo default por workspace: marcar uno desmarca el anterior. Desmarcar el default o borrarlo deja al workspace sin default.
  - ✅ tope de peso de cada archivo, el mismo que revisa la web antes de subir: fuentes 5 MB, logo 2 MB, intro y outro 50 MB. Pasado, un 400 en el campo («El video pesa más de 50 MB.»).

### G. Uso y facturación — `/uso`

Solo Dueño y Admin. El resto ve únicamente el saldo, en la barra.

#### G1. Resumen
- **Tarjetas:**
  - Saldo disponible, con el botón **Comprar tokens**.
  - Reservado.
  - Gastado este mes.
  - Plan actual, con su renovación y **Cambiar plan**.
- **Gráfico:** consumo por día del mes, con barras por tipo (proyectos, renders y SEO).
- **API:** ✅ `GET /api/v1/wallet/` (saldos, reservas abiertas con su proyecto y gastado del mes), `GET /api/v1/wallet/usage/` (el gráfico; hoy el SEO se cobra dentro de la creación y su columna llega en 0) y `GET /api/v1/subscription/`.

#### G2. Movimientos
- **Tabla:** fecha, concepto (con link al proyecto), tipo y monto (+ o −, en Geist Mono).
- **Estados de cada movimiento:**

| `Transaction` | Se muestra como |
|---|---|
| `DEPOSIT` + `COMPLETED` | Compra |
| `SPEND` + `RESERVED` | Reservado |
| `SPEND` + `COMPLETED` | Cobrado |
| `REFUND` + `COMPLETED` | Devolución |
| `SPEND` + `FAILED` | Devuelto (la reserva se liberó) |
| `PENDING` | Pendiente |

- **Filtros:** por tipo y por mes. Se puede exportar a CSV.
- **API:** ✅ `GET /api/v1/transactions/` (paginado, con totales por tipo) y `GET /api/v1/transactions/export/`. Nada escribe todavía una transacción `REFUND`: una reserva que se cae se ve como "Devuelto".

#### G3. Planes
- **Qué muestra:** igual que A6, con el plan actual marcado.
  - Pasar a otro plan pago (más caro o más barato) se paga y se aplica al momento, con un mes nuevo: lo que queda del período actual no se descuenta.
  - Pasar a un plan gratis se aplica al fin del período, con aviso de qué se pierde.
  - Una bajada programada o un pago de plan sin terminar se avisan arriba ("Tu plan pasa a X el …", "Estás pasando al plan X: falta el pago") con el botón **Seguir con {plan actual}**.
- **Seguir con {plan actual}:** solo cancela lo que el aviso muestra (la bajada, el pago o los dos). Nunca cambia el plan.
  - Si la pantalla quedó vieja (el pago se aprobó en otra pestaña, o empezó otro), no cancela nada: se relee la facturación y se muestra el plan de ahora con un aviso ("Tu plan cambió mientras tanto: ahora estás en el plan X. No cancelamos nada."), nunca "Listo: seguís con …".
  - Si lo que mostraba ya se resolvió en otro lado, la pantalla se pone al día sin aviso.
  - Mientras se confirma el pago al volver del checkout, el botón no aparece: el pago podría estar hecho.
- **Pasar a otro plan pago es una compra:** va al checkout y vuelve a `/uso/planes?compra=<id>`; el plan cambia cuando el pago se confirma.
- **API:** ✅ `GET /api/v1/subscription/`, `POST /api/v1/subscription/change/` y `POST /api/v1/subscription/cancel-pending/`. ⚠️ todavía nada cobra la renovación (PAY-02): al terminar el período pago, el workspace pasa al plan por defecto.

#### G4. Comprar tokens
- **Qué muestra:** 3 paquetes fijos con el precio en moneda local y un campo de cantidad libre.
- **Al pagar:** se va al checkout del proveedor de pagos y se vuelve a G5.
- **API:** ✅ `GET /api/v1/token-packages/`, `POST /api/v1/token-purchases/` y `GET /api/v1/token-purchases/:id/`. El proveedor lo elige `PAYMENTS_PROVIDER`; sin proveedor responde 501 y no crea nada. Con `simulated` (desarrollo y demo) el checkout es `/dev/checkout`, que no cobra.

#### G5. Resultado de la compra — `/uso/comprar/resultado?compra=<id>`
- **Qué muestra:** el Resumen (G1) con el resultado arriba: "Compra acreditada: +N tokens" con un toast y el saldo actualizado, el pago rechazado, o "Estamos confirmando tu pago." mientras el proveedor responde.
- **Si el pago era de un plan:** lleva a `/uso/planes?compra=<id>`.
- **API:** ✅ `GET /api/v1/token-purchases/:id/`.

### H. Ajustes del workspace — `/ajustes`

Navegación por secciones a la izquierda dentro de la página; en el móvil, una lista.

#### H1. General
- Nombre del workspace (Dueño y Admin).
- **Zona de peligro** (solo el Dueño):
  - Transferir el workspace.
  - Borrar el workspace, escribiendo su nombre para confirmar.
- **API:** ✅ `GET/PATCH/DELETE /api/v1/workspaces/:id/` y `POST /api/v1/workspaces/:id/transfer/` (quien transfiere queda como Admin).

#### H2. Miembros
- **Tabla:** nombre, email, rol (editable por el Admin) y estado (Activo, Invitación pendiente).
- **Acciones:** **Invitar** por email con rol, reenviar la invitación, quitar al miembro.
- **Contador:** "4 de 10 miembros" según `max_members`.
- **API:** ✅ `GET /api/v1/workspaces/:id/members/`, `PATCH` y `DELETE .../members/:memberId/`, `POST .../invitations/` y `POST .../invitations/:memberId/resend/`.

#### H3. Redes sociales
- **Qué muestra:** una fila por red con estado (Conectada como @usuario, Vencida, Sin conectar) y la acción **Conectar**, **Reconectar** o **Desconectar**. Si el plan no incluye conectar redes (Gratis), en lugar de Conectar y Reconectar va el candado con el plan que lo incluye; Desconectar sigue.
- **API:** ✅ `GET /api/v1/social-accounts/` (cualquier miembro), `POST /api/v1/social-accounts/connect/` (Dueño y Admin, en un plan pago y con el email verificado; la primera vez crea el perfil del espacio en el proveedor) y `DELETE /api/v1/social-accounts/:platform/` (Dueño y Admin; lo programado y lo que está en cola en esa red queda en error). Las opciones del creador de TikTok son un valor seguro: el proveedor no las da. Ver la [documentación de IA](../ia/05-seo-y-publicacion.md#flujo-conectar-redes).

#### H4. Valores por defecto
- **No existe como pantalla en el MVP.**
  - El default es el brand kit marcado.
  - El resto de la configuración se recuerda en el navegador (C1).

### I. Cuenta — `/perfil`

#### I1. Perfil
- **Campos:** nombre, email (cambiarlo pide verificar de nuevo), contraseña y apariencia (Sistema, Oscuro, Claro).
- **Salir:** cerrar sesión, o cerrar sesión en todos los dispositivos.
- **API:** ✅ `GET/PATCH /api/v1/me/` (nombre y email), `POST /api/v1/me/password/` y `POST /api/v1/auth/logout/` (esta sesión, o todas con `all_devices`).

#### I2. Notificaciones
- **Qué muestra:** un interruptor de email por cada tipo de la sección 1.11.
  - Los cinco funcionan igual: vienen prendidos y cada cambio se guarda solo. Apagar uno apaga el email, no la campana.
  - Con el email sin verificar, la pantalla dice que los emails no se mandan hasta verificarlo.
- **API:** ✅ `GET/PATCH /api/v1/me/notification-preferences/`.

### J. Piezas transversales

#### J1. Menú de comandos (⌘K)
- **Buscar** proyectos por título.
- **Ir a:** cualquier pestaña.
- **Acciones:** Nuevo proyecto, Comprar tokens, Cambiar tema, Cambiar de workspace.

#### J2. Notificaciones (campana)
- Un panel con las últimas 20, con un punto en las no leídas y "Marcar todo como leído".
- Cada notificación lleva a su proyecto o publicación (la de una publicación fallida, a Publicaciones con el detalle de esa publicación abierto: `/publicaciones?detalle=<id>`); la de un pago, a Uso › Movimientos.
- La de saldo bajo lleva a Uso › Comprar tokens.
- **Quién las recibe:** las de un proyecto y las de una publicación fallida, el dueño y los miembros activos del workspace; la de saldo bajo, el dueño y los admins (los que pueden comprar tokens); la de un pago, quien lo inició.
- **API:** ✅ `GET /api/v1/notifications/`, `POST /api/v1/notifications/:id/read/` y `POST /api/v1/notifications/read-all/`.

#### J3. Selector de workspace
- **Qué muestra:** los workspaces del usuario, con su plan y su rol en cada uno, y la opción **Crear workspace**.
- **Al cambiar:** lleva a Proyectos y carga los datos del workspace elegido, con el aviso "Ahora estás en {workspace}". Si la pantalla tiene cambios sin guardar, primero pregunta (D8).
- **Con otra pestaña:** el workspace activo es uno por navegador. Si la persona cambia de workspace en otra pestaña mientras esta tiene cambios sin guardar, esta pestaña se queda en su workspace y muestra un aviso fijo: "Cambiaste a {workspace} en otra pestaña. Esta sigue en {workspace} para no perder tus cambios.", con la acción **Cambiar a {workspace}**. Una vez guardados o descartados los cambios, el aviso queda sin el motivo ("…Esta sigue en {workspace}.") hasta que la persona cambie. Si mientras tanto ese workspace se borró o la sacaron de él, la pestaña pasa a otro y avisa: "Ya no tenés acceso a {workspace}: esta pestaña pasó a {workspace}. Lo que no habías guardado no se puede guardar." Sin cambios sin guardar, la pestaña sigue a la otra.
- **API:** la app manda el workspace activo en cada pedido (`X-Workspace-Id`) y la API lo respeta: listas, creación y permisos son los de ese workspace.

#### J4. Toasts
- Ver la sección 1.8.

### K. Sistema

- **K1. No encontrado (404):** "Esta página no existe", con un botón a Proyectos.
- **K2. Sin permiso (403):** "No tenés acceso a esto. Pedile a un admin del workspace."
- **K3. Error del servidor (500):** "Algo falló de nuestro lado", con un botón Reintentar.
- **K4. Sin conexión:** un banner fijo, "Sin conexión. Reintentando…", que se va solo.
- **K5. Mantenimiento:** una página simple con el horario estimado.
  - Aparece cuando el estado de la plataforma lo dice, o cuando la API responde el 503 del mantenimiento (solo `detail` en el cuerpo) o un 503 que no es JSON.
  - No es mantenimiento un 503 o un 502 con `error` o `code` (el error de un pedido puntual, por ejemplo un proveedor que no respondió): se muestra donde se hizo ese pedido. Tampoco el 502 o el 504 en HTML de nginx cuando Django está caído: eso se ve como error del servidor (K3) o sin conexión.
  - Mientras está a la vista, vuelve a preguntar el estado cada 10 s (una pestaña oculta no pregunta hasta volver al frente) y sale sola cuando el estado dice que terminó.

---

## 6. Diálogos

#### D1. Confirmar costo
- **Se abre:** antes de renderizar, de volver a renderizar (un clip, o todo el proyecto con otro formato y estilo) y de reintentar un clip.
- **Qué muestra:** el detalle (base × resolución + extras − descuento), el total, el saldo después y **Confirmar**.

#### D2. Saldo insuficiente
- **Se abre:** con una respuesta 402, o antes, si el estimado ya no alcanza.
- **Qué muestra:** "Necesitás 240 tokens y tenés 120", con **Comprar tokens** (G4) y **Cancelar**.

#### D3. Límite del plan
- **Se abre:** con un 403 de precios.
- **Qué muestra:** qué límite se pasó (duración, resolución o SEO), qué plan lo permite, **Ver planes** y **Cambiar opciones** (vuelve al formulario con el campo marcado).

#### D4. Borrar proyecto
- **Qué muestra:** "Se borran el video, los clips y las publicaciones programadas. No se puede deshacer."
- **Si hay publicaciones programadas:** las lista.
- **Si una publicación de uno de sus clips se está subiendo** (409 `post_processing`): no se borra y el diálogo muestra el mensaje del servidor, como al borrar un clip ("Una publicación de este proyecto se está subiendo: esperá a que termine para borrarlo.").
- **No se devuelve nada de lo ya cobrado.**

#### D5. Contenido bloqueado
- **Qué es:** el mensaje de moderación de la sección 4, con un link para escribir a soporte.
- **No se muestra** qué categoría disparó el bloqueo.

#### D6. Conectar red social
- **Qué muestra:** explica qué permisos pide la red y abre la ventana de la red. «Cancelar» cierra también esa ventana.
- **La ventana se abre en el clic,** vacía, y recibe la dirección de la red cuando el backend la da. Si el pedido falla, se cierra.
- **Si el navegador la bloquea:** dice "Tu navegador bloqueó la ventana." con el link **Abrir TikTok en otra pestaña**, y "Cuando termines de autorizar en TikTok, volvé acá. Esta pantalla se actualiza sola." Sigue consultando las cuentas igual.
- **Al volver:** muestra la cuenta conectada (deja de consultar las cuentas apenas aparece).
- **Sin el plan:** si el plan no incluye conectar redes, muestra el candado con el plan que lo incluye y no abre la red.
- **Errores con su mensaje:** el email sin verificar, y los que resuelve soporte (el tope de perfiles y un perfil a medio crear), muestran el mensaje del backend.
- **Email sin verificar:** debajo del mensaje ofrece «Reenviar el email de verificación» a la dirección de la cuenta, con la misma espera de 60 s que «Reenviar» en A3 (comparten la cuenta regresiva). Con el link abierto, «Continuar» ya conecta, sin recargar.

#### D7. Invitar miembro
- **Qué pide:** email (uno o varios separados por coma) y rol. Muestra cuántos lugares quedan en el plan.

#### D8. Cambios sin guardar
- **Se abre:** al salir del editor de clip o de un brand kit con cambios.
- **Opciones:** **Descartar** o **Seguir editando**.

#### D9. Sesión vencida
- **Se abre:** cuando no se pudo renovar el token, sobre una pantalla que necesita la sesión o sobre cualquiera donde el perfil ya había cargado.
- **Qué hace:** pide la contraseña sin perder la pantalla actual.
- **Sin el perfil cargado** (el navegador tenía guardada una sesión que ya no sirve): pide también el email, ya escrito con el de esa cuenta si el navegador lo recuerda.
- **No se abre** sobre Iniciar sesión ni sobre las páginas públicas. Ahí esa pestaña deja de usar la sesión vieja y el login avisa «Tu sesión venció. Iniciá sesión de nuevo.», con el email ya escrito. En una primera visita, sin sesión guardada, no aparece nada de esto.
- **Después de cerrar sesión no se abre:** un pedido que estaba en camino y recibe su 401 cuando la sesión ya se cerró (por ejemplo, tras «Cerrar sesión en todos los dispositivos») no abre este diálogo sobre el login.
- **Varias pestañas:** la pestaña del login no borra la sesión guardada, así que otra pestaña con este diálogo abierto conserva su pantalla. Si la sesión desaparece del navegador (se cerró en otra pestaña), el diálogo se cierra y la app va al login.
- **El email recordado:** el navegador guarda de quién es la sesión (`oc.auth.email`) cuando carga el perfil y lo borra al cerrar sesión. En una computadora compartida, si la persona nunca cerró sesión, su email aparece escrito en el login o en este diálogo cada vez que alguien entra, hasta que alguien inicie o cierre sesión.

#### Detener render
- **Se abre:** con **Detener render**, el botón que la cabecera del proyecto muestra mientras renderiza. Lo usan Dueño, Admin y Editor.
- **Qué muestra:** "¿Detener el render?", con **Detener render** y **Seguir renderizando**.
  - Los clips que todavía no empezaron a renderizarse se detienen y se devuelven sus tokens.
  - Los que ya se están renderizando terminan y se cobran: un render nunca se corta por la mitad.
  - Dice cuántos clips hay en cola y cuántos renderizándose.
- **El botón se ve deshabilitado, con el motivo, cuando no puede detener nada:**
  - "Los clips ya se están renderizando: terminan y se cobran" (no queda ninguno en cola).
  - "El primer render del video completo no se puede detener: ya está pago con la creación del proyecto". Un video completo que se renderiza de nuevo sí se detiene, y queda el video anterior.
- **Al terminar:** un toast dice qué pasó, por ejemplo "Detuviste el render: 3 clips sin renderizar. Te devolvimos 90 tokens." Si quedan clips terminando, la devolución llega cuando termina el último ("Cuando termine te devolvemos unos 90 tokens."). Si el render ya había terminado: "El render ya había terminado."
- **Después:** un clip detenido que nunca se renderizó queda en Error y se renderiza con **Reintentar** o con "Renderizar todo de nuevo", pagando ese render. La pestaña Actividad lo registra ("Render detenido: N clips sin renderizar. Te devolvimos X tokens.").

#### Renderizar de nuevo con otro formato y estilo
- **Se abre:** con **Cambiar formato y estilo** en el editor de clip (D4), con el título "Renderizar todo de nuevo", y con "Volver a renderizar con otro estilo" en Resultado (D5).
- **Qué se elige:** formato (9:16 Vertical, 1:1 Cuadrado o 16:9 Horizontal), estilo de edición, layout (con la esquina de la cámara en PiP, y el color del borde y el texto en Trending), Seguir caras, Quitar silencios y subtítulos (tamaño, posición, color y palabras por línea).
- **Qué no cambia:** la resolución y el recorte de cada clip.
- **Brand kit:** no se elige acá (se guarda gratis en el proyecto), pero este render lo aplica: "Este render aplica el brand kit del proyecto: la fuente, los colores de los subtítulos y el logo. Si cambiaste el kit, los clips lo toman acá."
- **Aplica a todo el proyecto:** se renderizan de nuevo todos sus clips, cada uno con su recorte guardado. No hay estilo por clip.
- **Costo:** abajo se ve el costo estimado, que depende de la duración y de la resolución, no del formato ni del estilo. **Ver el costo** pasa a [confirmar costo](#d1-confirmar-costo); si el saldo no alcanza, abre [saldo insuficiente](#d2-saldo-insuficiente).
- **No deja seguir, y dice por qué:**
  - Un clip tiene publicaciones programadas o saliendo: "cancelalas o esperá a que salgan antes de cambiar el formato".
  - La suma de los clips pasa lo que el plan renderiza por vez, con el link **Ver planes**.
- **Sin cambios:** avisa "Todavía no cambiaste nada: saldría el mismo video." Si los clips no tienen todavía el estilo guardado del proyecto (`render_outdated`), dice en cambio "Los clips todavía no tienen el estilo guardado del proyecto: este render lo aplica."

---

## 7. Fuera del MVP (decidido)

- Plantillas por nicho (EXTRA-01).
- Miniaturas con IA (`has_thumbnail_engine`).
- Estilo por clip y capas en el editor (texto, imagen, música).
- Métricas de rendimiento de las publicaciones (vistas, likes).
- Comentarios y colaboración en tiempo real.
- Login social y SSO.
- Claves de API para integraciones.
- App móvil nativa.
- Landing de marketing (este mapa empieza en Precios y Login).
- **Herramientas internas** (overrides de moderación, re-despachar proyectos): siguen en el admin de Django. La API ya tiene `POST /api/v1/projects/:id/redispatch/`, pero ninguna pantalla lo usa.

---

## 8. Huecos de backend

Lo que el frontend necesita y hoy no existe, en orden de prioridad. El detalle endpoint por endpoint, con lo que ya existe, está en `front/src/api/CONTRACT.md`:

| # | Qué falta | Pantallas que bloquea | Prioridad |
|---|---|---|---|
| 1 | ~~Registro, reenviar la verificación y recuperar contraseña~~ Resuelto: `POST /auth/register/`, `/auth/verify-email/resend/`, `/auth/password-reset/` y `/auth/password-reset/confirm/`. Sigue faltando: el 403 del login para la cuenta sin verificar | A2, A3, A4 | — |
| 2 | ~~`GET/PATCH /me` con workspaces, rol en cada uno y workspace activo~~ Resuelto (PR #135): `GET/PATCH /me/` y `POST /me/password/`. Cerrar sesión ya está (`POST /auth/logout/`). Los endpoints de workspace también: `GET/POST /workspaces/`, `GET/PATCH/DELETE /workspaces/:id/`, `.../transfer/` y los de miembros | Barra, J3, H1, I1 | — |
| 3 | ~~Roles aplicados en la API (tabla 1.7)~~ Resuelto: la API aplica los roles sobre el workspace de `X-Workspace-Id` y responde 403 con el motivo | Todas | — |
| 4 | ~~Wallet y transacciones, con vínculo al proyecto y estado "devuelto" visible~~ Resuelto: `GET /wallet/`, `GET /wallet/usage/`, `GET /transactions/` y `GET /transactions/export/`; cada reserva lleva su proyecto y una que se cae se muestra "Devuelto". Sigue faltando: nada escribe una transacción `REFUND` | Barra, D1, G1, G2 | — |
| 5 | ~~Link de descarga firmado por clip~~ Resuelto: `GET /clips/:id/download/` | D3, D4 | — |
| 6 | ~~Endpoint de precios (la fórmula) para el estimado~~ Resuelto: `GET /pricing/` y `POST /pricing/estimate/`, además de `GET /plans/` | C1, A6, G3 | — |
| 7 | ~~Campo `render_resolution` al crear, y alinear el render por defecto con el precio~~ Resuelto: se elige al crear y el render por defecto es 720p, como el precio | C1 | — |
| 8 | ~~Crear, editar, cancelar y reintentar `ScheduledPost`~~ Resuelto: `POST /scheduled-posts/` y `/bulk/`, `PATCH /scheduled-posts/:id/`, `.../cancel/`, `.../retry/` y `.../regenerate-seo/`, además de listar y ver. Ninguno llama a la red. El publicador ya usa el texto del usuario y las opciones de TikTok, guarda el link y espera el texto con IA antes de salir | E1, E2 | — |
| 9 | ~~Beat que corra `dispatch_scheduled_posts_batch`~~ Resuelto: `CELERY_BEAT_SCHEDULE` lo corre cada 5 min con el servicio `beat` | E1, E2 | — |
| 10 | ~~Conectar redes por workspace (Ayrshare)~~ Resuelto: `GET /social-accounts/`, `POST /social-accounts/connect/` y `DELETE /social-accounts/:platform/`. Siguen pendientes: las opciones reales del creador de TikTok y el webhook del proveedor (una cuenta que se desvincula del lado de la red se ve en la próxima lectura) | E1, H3 | — |
| 11 | ~~Endpoint de clip: renombrar, recortar, volver a renderizar y reintentar~~ Resuelto: `GET/PATCH/DELETE /clips/:id/`, `POST /clips/:id/render/` y `POST /clips/:id/retry/` | D3, D4 | — |
| 12 | ⚠️ Suscripción y compras: ya están `GET /subscription/`, `POST /subscription/change/`, `.../cancel-pending/`, `GET /token-packages/` y `POST /token-purchases/`, con el proveedor de `PAYMENTS_PROVIDER` (en desarrollo y en la demo, el simulado). Falta la pasarela real con sus webhooks y cobrar la renovación (PAY-02) | G3, G4, G5 | P1 |
| 13 | ~~Invitaciones: crear, reenviar y aceptar~~ Resuelto: `POST /workspaces/:id/invitations/`, `.../invitations/:memberId/resend/`, `POST /invitations/preview/` y `POST /invitations/accept/` | A5, H2 | — |
| 14 | ~~Paginación y filtro por estado en proyectos~~ Resuelto: `GET /projects/` pagina de a 25, con `status_group`, `search`, `ordering` y `status_counts` | B2 | — |
| 15 | ~~Tiempos por etapa del pipeline~~ Resuelto: `stage_timings` en `GET /projects/:id/` | D1 | — |
| 16 | ~~Notificaciones~~ Resuelto: la campana (`GET /notifications/`, `POST /notifications/:id/read/`, `POST /notifications/read-all/`) avisa de listo para revisar, render terminado, proyecto fallido, publicación fallida, saldo bajo y pagos; las preferencias de email: `GET/PATCH /me/notification-preferences/` | J2 | — |
| 17 | ~~Descargar todo en .zip~~ Resuelto: `POST /projects/:id/clips/download/` | D3 | — |
| 18 | ~~Tiempo estimado del proceso ("Listo para revisar en ≈ 12 min")~~ Resuelto: `eta_seconds` en `POST /pricing/estimate/` y en el proyecto mientras se procesa | C1, D1 | — |
| 19 | ~~Total reservado del workspace con el detalle por proyecto~~ Resuelto: `reserved_balance` y `reservations` en `GET /wallet/` | G1, barra | — |
| 20 | ~~Pipeline propio para `single_edit`: un solo video de salida, sin revisión~~ Resuelto: el video entero es un solo clip que se renderiza sin revisión; solo con archivo subido | C1, D5 | — |
| 21 | ✅ Envío de los emails transaccionales en texto y HTML simple (verificar, recuperar, invitación, listo para revisar, render terminado, fallo con devolución, publicación fallida, saldo bajo). Faltan las plantillas con el diseño de N1 a N8 | A2–A5, J2, I2 | P1 |
| 22 | ~~Tope de peso del archivo al subir~~ Resuelto: `MAX_UPLOAD_BYTES` (2 GB, en `GET /pricing/` como `upload_max_size_bytes`). Más pesado es un 413 `file_too_large`, antes de leer el cuerpo y de reservar tokens | C1 | — |
| 23 | Aplicar el brand kit en el render. **Lo básico está hecho**: la fuente principal y los colores de texto y de fondo en los subtítulos, y el logo sobre el video ([06](../ia/06-render-caras-y-hablante.md#el-brand-kit-en-el-render)). Falta: la intro y el outro, el color de la palabra activa (los subtítulos no resaltan palabras), la fuente secundaria y elegir la esquina del logo | C1, D1, D4, D5, F1, F2 | Parcial |

---

## 9. Decisiones para validar con el equipo

Están tomadas para poder diseñar. Si alguien no está de acuerdo, se cambian acá primero:

1. **Barra superior sin barra lateral.** Hay solo cinco secciones, así que no hace falta más.
2. **Oscuro por defecto.**
3. **El editor de clip del MVP solo recorta y renombra.** El formato y el estilo son del proyecto: se cambian para todos sus clips, con un render pago, desde el botón **Cambiar formato y estilo** del editor o desde Resultado.
4. **"Renderizar sin revisar" viene apagado**, así el usuario siempre ve los clips antes de pagar el render.
5. **Lo que el plan no incluye se muestra bloqueado, no oculto.**
6. **Al borrar un proyecto no se devuelve lo cobrado.**
7. **Valores por defecto en el navegador**, sin pantalla propia.
8. **El brand kit se aplica en lo básico y nunca se cobra aparte.** El render aplica su fuente, sus colores de subtítulos y su logo (hueco 23, parcial); la intro y el outro todavía no, y cada pantalla que lo elige o lo muestra lo dice. Guardarlo es gratis; renderizar de nuevo para aplicarlo cuesta lo que cualquier render.

### 9.1 Decisiones que salieron del diseño

Se agregaron en la segunda ronda del canvas, después de una revisión de diseño de las 42 pantallas. Rigen igual que el resto del documento:

1. **Presets en Nuevo proyecto (C1).**
   - Una fila "Punto de partida" con "Mi última configuración" (la regla de recordar de C1) más Podcast, Gaming, Clase y Vlog. Cada preset define estilo, layout, subtítulos e inteligencia.
   - Estilo, Subtítulos e Inteligencia quedan plegados bajo "Personalizar", con el valor actual a la vista.
   - Ninguna opción del spec se quitó: solo se plegó.
2. **Tiempo estimado.** El resumen de C1 y la cabecera de D1 muestran "Listo para revisar en ≈ X min" (hueco 18, resuelto). La cabecera lo muestra también mientras el proyecto está en cola, y la lista de proyectos (B2) lo resume como "≈ X min". El mismo estimado se escribe igual en las tres pantallas: en segundos por debajo del minuto ("≈ 40 s") y en minutos desde ahí.
3. **Lista de proyectos (B2).**
   - Filas de alto fijo (72 px).
   - El estado va en una sola línea: la etiqueta de la sección 3 más un texto corto ("Hay mucha demanda. Arranca solo.", "Te devolvimos 1.755 tokens"). El texto completo de la sección 3 queda en el tooltip y en la pantalla del proyecto.
   - "Creado por" muestra solo el avatar.
4. **Cabecera de proyecto única.**
   - Resumen, Clips, Transcripción y Actividad usan la misma cabecera: miniatura, título, estado, datos y una sola acción principal. Solo cambia el contenido de la pestaña.
   - Revisión (D2) y Editor (D4) usan la versión compacta, y el título del editor es el nombre del clip.
5. **Revisión (D2).**
   - El puntaje lleva una banda: Excelente, Bueno o Flojo.
   - "Por qué" muestra 2 o 3 etiquetas cortas sacadas de `ai_reasoning`, más la frase completa. No se inventan sub-puntajes.
   - Atajos de teclado: `A` incluir, `X` excluir y `↑`/`↓` para moverse, además de `I`, `O` y espacio.
6. **Clips (D3).**
   - En la pestaña Clips la cabecera no tiene acción principal, porque ya estás en los clips.
   - "Publicar varios" pasa a ser "Seleccionar". Activa un modo de selección con casillas en las tarjetas y una barra que dice "N seleccionados · Publicar · Descargar · Cancelar".
   - Los estados "Renderizando" y "Error" ("No se pudo generar y no se cobró. Reintentar cuesta tokens.") se muestran en una sección "Otros estados" de la pantalla y en el sistema visual. La tarjeta de error es neutra: el rojo va solo en el ícono y la etiqueta.
7. **Publicar (E1).**
   - El orden es Clip → Redes → Cuándo → detalle por red.
   - En la pestaña de TikTok la privacidad va primero.
   - El chequeo de requisitos queda en una línea y cuenta la privacidad de TikTok como requisito: "3 de 4 requisitos · falta elegir quién puede ver el video".
8. **Miembros (H2).** Una invitación pendiente ocupa un lugar del plan. Con 9 miembros y 1 invitación en el plan Pro (10 lugares), "Invitar" se desactiva y explica por qué.
9. **Ajustes y Perfil (H, I).** En lugar de cajas apiladas con su propio botón, una columna de filas: título y descripción a la izquierda, control a la derecha. La zona peligrosa queda aparte.
10. **Uso (G1).** El reservado se muestra dentro de la tarjeta de saldo, con el detalle por proyecto.
11. **Planes (A6 y G3).**
    - Misma tarjeta y mismos textos en las dos pantallas.
    - Una función bloqueada se ve como un candado y su nombre, con el plan que la incluye a la derecha ("Plan Creador").
    - El acento marca el plan recomendado. En G3, el plan actual lleva el borde fuerte y la etiqueta "Tu plan".

### 9.2 Pantallas agregadas en la cuarta ronda

Completan los estados y variantes que el mapa mencionaba y no tenían dibujo propio. Todas están en el canvas:

| Código | Pantalla | Qué agrega |
|---|---|---|
| B1 paso 1 y paso 3 | Bienvenida | Los otros dos pasos del onboarding |
| B2 grilla | Proyectos en vista de grilla | La vista alternativa y el menú de una tarjeta abierto (abrir, renombrar, duplicar configuración, borrar) |
| C1 errores | Errores al crear | Cada error de subida de la sección 4, la subida cortada y el saldo que no alcanza |
| C1 link | Pegar link | El link reconocido con su duración, y los links que no se pueden bajar o que superan el plan |
| C1 plan Gratis | Nuevo proyecto con plan Gratis | Los candados del plan, la marca de agua y el costo con 300 tokens |
| D1 Transcripción | Pestaña Transcripción | Texto completo con búsqueda, los tramos que se volvieron clips y descarga .txt/.srt |
| D1 Actividad | Pestaña Actividad | Quién hizo qué y los movimientos de tokens del proyecto |
| D2 sin sugerencias | Revisión sin sugerencias | El caso borde: elegir momentos desde la transcripción |
| D5 | Resultado del video completo | Ver arriba |
| E1 Instagram | Publicar en Instagram | La pestaña de Instagram y el texto pasado del límite |
| E1 varios | Publicar varios clips | Redes compartidas, "uno por día a las 18:00", el texto que todavía se está generando y la revisión del calendario |
| E2 mes y vacío | Publicaciones | Vista de mes y sin nada programado |
| F1 vacío | Brand kits | Sin kits |
| G5 | Resultado de la compra | Compra acreditada y pago rechazado |
| Rol Editor y Rol Lector | Uso visto por un Editor, Clips visto por un Lector | Cómo se ven los permisos de la tabla 1.7 |
| M6 a M12 | Teléfono | Clips, editor simplificado, publicaciones, uso, ajustes, brand kits y login |
| N1 a N8 | Emails | Verificar, recuperar contraseña, invitación, listo para revisar, render terminado, fallo con devolución, publicación fallida y saldo bajo |

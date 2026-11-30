# Contrato de la API de OneCreator

> Archivo generado desde `src/api/contracts/*.ts` con `npm run contract:doc`. No lo edites a mano: cambiá el contrato y volvé a generarlo. Un test falla si queda desactualizado.

Este es el contrato de integración entre el frontend (`front/`) y el backend Django (`back/`). Cada endpoint está descripto una sola vez, con esquemas [zod](https://zod.dev); de ahí salen los tipos de TypeScript, los hooks (`src/api/hooks/`), los mocks (`src/api/mocks/`) y este documento.

**83 endpoints:** 80 existen hoy en el backend, 3 existen en parte y 0 son propuestos para los huecos de la [sección 8 del mapa de pantallas](../../../documents/producto/mapa-de-pantallas.md#8-huecos-de-backend).

## Cómo leerlo

- **✅ existe:** los nombres de los campos están copiados del serializer o la vista de DRF que se cita.
- **⚠️ existe en parte:** el endpoint está, pero al frontend le falta algo (se dice qué en la nota).
- **❌ falta (propuesto):** no existe. La forma es una propuesta REST para el hueco indicado; si el backend la cambia, se cambia primero en `src/api/contracts/`.
- Un campo con `?` es opcional. Los tipos con nombre (`Project`, `Clip`…) están detallados en [Esquemas](#esquemas).

## Convenciones

- **Base:** `NEXT_PUBLIC_API_URL` (por defecto `http://localhost:8000`). Las rutas llevan la barra final de DRF.
- **Sesión:** `Authorization: Bearer <access>` con el JWT de `POST /api/token/`. Ante un 401 el cliente renueva una vez con `POST /api/token/refresh/` (el backend rota el refresh) y repite el pedido; si la renovación falla, abre el diálogo de sesión vencida. Cambiar la contraseña revoca todos los tokens emitidos antes (en todos los dispositivos) y responde un par nuevo, que el cliente guarda para seguir con sesión. El login, la renovación y los endpoints que piden `current_password` tienen límite de intentos: 429 con un `detail` en castellano que dice cuánto esperar.
- **Tiempo de espera:** un pedido sin respuesta completa en 30 s (`REQUEST_TIMEOUT_MS`) se corta y falla como error de red (`NetworkError`, con el mismo reintento y el mismo mensaje). Los que siguen trabajando en el servidor después de recibir el pedido esperan 180 s (`timeoutMs`): crear un proyecto (valida el video, lo mueve al storage, calcula el precio y reserva), guardar o duplicar un brand kit, armar el .zip y exportar los movimientos. En una subida multipart el reloj arranca cuando el archivo terminó de salir; mientras sube, se corta si pasa un minuto sin avanzar. Un pedido que cambia algo (todo lo que no es `GET`) y vence **puede haberse hecho**: `NetworkError.outcomeUnknown` lo marca, la UI dice «Puede que se haya hecho igual: revisá antes de probar de nuevo» en lugar de «No pudimos conectar», y vuelve a leer los datos.
- **Workspace activo:** el cliente manda `X-Workspace-Id` en cada pedido con sesión, y el backend lo respeta (PR #125): las listas traen solo lo de ese workspace, y un id mal formado, inexistente o de un workspace donde el usuario no es miembro **activo** (una invitación pendiente no cuenta) responde 404 «No encontramos ese espacio de trabajo.». Sin el header usa el workspace más antiguo del usuario. `GET /me` no lo lee: su `active_workspace_id` es el último workspace que la persona eligió (`PATCH /me`), mientras siga teniendo acceso; si no, el más antiguo. Al cambiar de workspace el cliente primero sale de la pantalla y recién después cambia el id, para que ninguna pida su dato en el workspace equivocado.
- **Roles:** el backend aplica la tabla 1.7 del mapa (PR #125). El Lector solo lee; el Editor crea y edita, y borra solo los proyectos que subió; redes, miembros, plan y nombre del workspace son del Dueño y los Admin. Un rol que no alcanza recibe 403 `{ detail }` con una frase en español («Con el rol Lector podés ver, pero no crear ni cambiar nada. Pedile acceso a un admin.»), sin `code`: la UI la muestra tal cual y nunca la confunde con un límite del plan (D3), que se reconoce por su `code` o por el texto de `PricingEngine`.
- **JSON en snake_case**, como el backend. Ids UUID. Fechas ISO 8601 en UTC.
- **Decimales:** un `DecimalField` de un serializer llega como string (`"4860.0000000000"`); un `Decimal` que la vista pone directo en la respuesta (`tokens_reserved`, `final_cost`, `required`) llega como número, porque el encoder de DRF lo pasa a float. El esquema `Decimal` acepta los dos y entrega un número.
- **Colores:** el backend los guarda como texto libre de hasta 7 caracteres. Los pedidos mandan siempre `#RRGGBB` (`HexColor`); las respuestas aceptan cualquier texto (`ColorValue`) y la UI los normaliza con `normalizeHex()`.
- **Booleanos en multipart:** DRF lee como `false` un booleano que no viene en un formulario multipart, sin mirar el default del modelo. En el backend eso ya no pasa con los booleanos del modelo: desde el PR #126, `VideoProjectSerializer` y `BrandKitSerializer` usan `_NOT_SENT_BOOLEANS`, que hace de cada uno un `_NotSentBooleanField` (el PR #121 lo había hecho solo para `add_subtitles`). «No enviado» es un caso propio: al crear toma el default del modelo y al editar no cambia lo que había. Al crear, un valor vacío (`""`) también cuenta como no enviado. `use_seo` no es columna: se lee solo al crear, y si no viene es `false`. `add_subtitles` tiene default `true`: en `POST /projects/` el cliente lo manda igual, con lo que muestra el formulario. En `from-prompt` lo deja afuera salvo que la persona lo haya elegido: un campo que viaja cuenta como explícito (`pte_explicit`) y le gana al texto, así que mandarlo siempre impediría que «sin subtítulos» en el prompt funcione.
- **Idioma:** el backend responde con `LANGUAGE_CODE = "en-us"`, así que los mensajes propios de DRF llegan en inglés. La UI no los muestra tal cual: `errorMessage()`, `fieldError()` y `translateFieldError()` (`src/lib/error-messages.ts`) traducen los conocidos y caen a un texto genérico en español.
- **Descargas:** los links firmados son de otro origen, y ahí el navegador ignora el atributo `download`. Para que el archivo se guarde en lugar de reproducirse, R2 tiene que firmar con `ResponseContentDisposition=attachment; filename="…"`. `downloadUrl()` abre esos links en una pestaña nueva para no reemplazar la app.
- **503:** solo un 503 sin `error` ni `code` cuenta como posible mantenimiento: el del middleware de mantenimiento (`{ detail }`) o el de un proxy con el backend caído (que ni siquiera es JSON). Por sí solo no saca la app: hace que pregunte `GET /api/v1/status/` en el momento. La página de mantenimiento (K5) aparece solo si el estado dice mantenimiento o responde él mismo 503; si no, queda el error de ese pedido donde se hizo. Con la página puesta, el estado se vuelve a preguntar cada 10 s mientras la pestaña está a la vista (y en el momento al volver a ella), y la app vuelve cuando deja de decir mantenimiento y de responder 503. Un 503 de un endpoint trae `error` y casi siempre `code` (almacenamiento caído, cola que no tomó el trabajo, herramienta que no está): es un error de ese pedido, se muestra donde se hizo y el resto de la app sigue andando (`isMaintenance()` en `src/api/client.ts`, `src/shell/MaintenanceGate.tsx`).
- **Listas paginadas:** `{ count, next, previous, results }` con `page` y `page_size` (25 por defecto, 100 como máximo), como `PageNumberPagination`. Una página que no existe responde 404 `{ detail: "Página inválida." }`. Proyectos (hueco 14, resuelto), movimientos y publicaciones ya paginan así en el backend.
- **Errores:** validación de DRF `{ "campo": ["mensaje"] }`; vistas propias `{ "error": "mensaje", "required"?: "117.00" }`; permisos y 404 `{ "detail": "mensaje" }`. Propuesto: sumar `code` legible por máquina (`duration`, `resolution`, `seo`, `scheduling`, `crossposting`, `seats_exceeded`, `email_not_verified`, `account_not_connected`, `permission_denied`) y, en los errores de campo, ítems `{ "message", "code" }`.
- **402** siempre abre el diálogo de saldo insuficiente y **403 de precios** el de límite del plan.
- **La tabla de roles, en los dos lados:** la tabla 1.7 del mapa está en `src/lib/permissions.ts` (`MATRIX`) y el backend la copia en `ROLE_MATRIX` (`back/apps/core/permissions.py`, PR #125). Que las dos digan lo mismo lo cuida un test de cada lado contra `src/lib/role-matrix.json`, que escribe `python manage.py export_role_matrix` desde `ROLE_MATRIX`: si una tabla cambia sin la otra, falla nombrando el rol y la acción. Lo que la UI deshabilita, la API lo rechaza con el 403 de **Roles**: `{ detail }` en español, sin `code`. Sumar `code: "permission_denied"` sigue propuesto (diferencia 17).

## Diferencias encontradas con el backend de hoy

| # | Qué pasa hoy | Qué espera el frontend |
|---|---|---|
| 1 | ~~`GET /api/v1/projects/` devuelve un array sin paginar y sin filtros.~~ Resuelto: pagina de a 25, con `status_group`, `search`, `ordering` y `status_counts`, y cada fila va sin `transcript_data`, `ai_rationale_log` ni `metadata.full_text` (`VideoProjectListSerializer`). | El cliente solo acepta la página: un array ya no es una respuesta válida. La transcripción y el registro de la selección se leen de `GET /api/v1/projects/:id/`. |
| 2 | El código de `InvalidUploadError` (`not_a_video`, `too_long`…) no llega en el 400: DRF solo manda el mensaje. | `{ "source_file": [{ "message", "code" }] }`. Mientras tanto el frontend reconoce el código por el texto (`uploadErrorCode()` en `src/lib/error-messages.ts`). |
| 3 | Los 403 de `PricingEngine` traen un mensaje en inglés sin código (`Video duration (…) exceeds your plan limit`). | `code` (`duration`, `resolution`, `seo`) y `limit`. Mientras tanto se reconoce por el texto (`planLimitKind()`). |
| 4 | El rol del modelo es `viewer` (`WorkspaceMember.Role.VIEWER`); el mapa lo llama «Lector». | El contrato usa los valores del backend (`admin`, `editor`, `viewer`) más `owner` derivado de `Workspace.owner`. «Lector» es solo la etiqueta. |
| 5 | ~~`POST/GET /api/v1/clips/{id}/preview/` (PTE-03) figuraba fuera del MVP en el mapa (§7).~~ Resuelto: existe y el mapa lo da dentro del MVP. | Está en el contrato como existente. |
| 6 | `VideoProjectSerializer.create` lee `subtitle_scale_factor` del pedido y lo asigna a un atributo que el modelo no tiene: se pierde. | El frontend no lo manda; el tamaño va en `subtitle_size`. |
| 7 | `subtitle_size` se guarda en `metadata.subtitle_size` al crear, además del campo del modelo. | El frontend lee el campo `subtitle_size` del proyecto. |
| 8 | `brand_kit_name` no viene cuando el proyecto no tiene brand kit (DRF omite el campo). | Opcional en el esquema. |
| 9 | Un `SPEND` devuelto queda `FAILED`; no hay estado «devuelto» ni vínculo proyecto ↔ transacción. | `Transaction.kind` (`released`, `refund`…), `Transaction.project` y `Project.cost { amount, state, transaction_id }`. |
| 10 | ~~`BrandKit.is_default` no era único por workspace.~~ Resuelto en el backend: marcar un kit desmarca el resto en la misma transacción, y la base lo cuida con una restricción única parcial. | Nada pendiente. `demoteOtherDefaults()` queda como red para un backend anterior. |
| 11 | Los links no pasan por la validación de duración del plan. | `POST /projects/probe-link/` (propuesto) reconoce el link y responde 403 si supera el plan. |
| 12 | `error_log` de una publicación guarda el texto de la excepción. | `error_message` legible y `error_code`; `error_log` no se muestra. |
| 13 | `approve-paper-edit` responde 400 `{ error }` para un proyecto que ya no está en revisión («…no está en espera de aprobación. Estado actual: rendering») y para un límite del plan («Error en el motor de precios: …»). El 409 solo sale en la carrera de dos aprobaciones. | Propuesto: 409 con `code: "not_awaiting_approval"` y 403 con `code` (`duration`, `resolution`). Mientras tanto `approveErrorKind()` los reconoce por el texto: el primero avisa y lleva a Clips, el segundo abre el diálogo de límite del plan. |
| 14 | Resuelto en el backend (PR #125): CORS admite `X-Workspace-Id` y las vistas leen el workspace activo de ese header, con los roles aplicados. | Nada pendiente. |
| 15 | `LANGUAGE_CODE = "en-us"`: los errores propios de DRF llegan en inglés («This field is required.», «You do not have permission to perform this action.»). | `LANGUAGE_CODE = "es"` (o `es-ar`). Mientras tanto la UI traduce los conocidos y no muestra texto en inglés. |
| 16 | El 409 de `PATCH /projects/{id}/` mientras se renderiza trae solo `{ detail }`: el código `project_rendering` de la excepción no llega al cuerpo. | `{ detail, code }`. El frontend solo manda `title`, que siempre se puede cambiar. |
| 17 | Un 403 de permisos de DRF (`PermissionDenied`) tampoco trae código. | `code: "permission_denied"`. El frontend trata como límite del plan solo los 403 con un código de plan o con un mensaje de `PricingEngine`; el resto es un 403 de rol. |
| 18 | Resuelto en el backend (PR #121 para `add_subtitles`, PR #126 para el resto): un booleano del modelo que un formulario multipart no manda ya no se lee como `false`. Es «no enviado»: al crear toma el default del modelo (`true` en `add_subtitles`) y al editar no cambia. Lo aplican `VideoProjectSerializer` y `BrandKitSerializer` con `_NOT_SENT_BOOLEANS`. | Nada pendiente. El frontend manda `add_subtitles` en `POST /projects/` y lo deja afuera en `from-prompt` salvo que la persona lo haya elegido. |
| 19 | Los links de descarga firmados no fuerzan la descarga. | Firmar con `ResponseContentDisposition=attachment` (ver Convenciones). |
| 20 | «Renderizar sin revisar» que no se puede pagar deja `metadata.auto_render_skipped` (`insufficient_funds` o `plan_limit`) y el proyecto en revisión; al re-despachar sin saldo falla con `AutoRenderNotPaid`. | Está en el contrato (`ProjectMetadata`, `KNOWN_PIPELINE_ERROR_CODES`). Falta sumar el mensaje de `AutoRenderNotPaid` a la sección 4 del mapa. |

## Resumen

| Método | Ruta | Qué hace | Backend | Pantallas |
|---|---|---|---|---|
| POST | `/api/token/` | Inicia sesión con email y contraseña; devuelve el par JWT. | ✅ existe | A1, D9 |
| POST | `/api/token/refresh/` | Renueva el token de acceso. El backend rota el refresh (ROTATE_REFRESH_TOKENS). | ✅ existe | A1, D9 |
| POST | `/api/v1/auth/register/` | Crea la cuenta y manda el email de verificación. | ✅ existe | A2, A5 |
| POST | `/api/v1/auth/verify-email/` | Verifica el email con el token del link. El de una cuenta nueva verifica e inicia la sesión en el navegador que se registró (`signup_nonce`) o con la sesión de esa cuenta; en otro no cambia nada. El de un cambio de email (I1) pide la sesión de esa cuenta. Nunca cambia la sesión por la de otra cuenta. | ✅ existe | A3 |
| POST | `/api/v1/auth/verify-email/resend/` | Reenvía el email de verificación (una vez cada 60 s). Responde 204 exista o no el email y esté o no verificado, como recuperar contraseña. | ✅ existe | A3 |
| POST | `/api/v1/auth/password-reset/` | Pide el link para recuperar la contraseña. Siempre responde 204, exista o no el email. | ✅ existe | A4, D9 |
| POST | `/api/v1/auth/password-reset/confirm/` | Define la contraseña nueva con el token del link. Responde 204 sin tokens: la UI inicia sesión con el email del link y la contraseña nueva. | ✅ existe | A4 |
| POST | `/api/v1/auth/logout/` | Cierra la sesión: invalida el refresh. Con `all_devices`, todos los del usuario. | ✅ existe | I1, Barra |
| GET | `/api/v1/me/` | Perfil del usuario con sus workspaces, el rol en cada uno y el workspace activo. | ✅ existe | Barra, B1, B2, J3, I1 |
| PATCH | `/api/v1/me/` | Actualiza nombre, email, tour, uso elegido en la bienvenida y workspace activo. | ✅ existe | B1, B2, J3, I1 |
| POST | `/api/v1/me/password/` | Cambia la contraseña y cierra las demás sesiones. Responde un par JWT nuevo: el cliente lo guarda y sigue con sesión. | ✅ existe | I1 |
| GET | `/api/v1/me/notification-preferences/` | Qué emails recibe el usuario, por tipo. | ✅ existe | I2 |
| PATCH | `/api/v1/me/notification-preferences/` | Prende o apaga los emails por tipo. | ✅ existe | I2 |
| GET | `/api/v1/workspaces/` | Workspaces del usuario. | ✅ existe | J3 |
| POST | `/api/v1/workspaces/` | Crea un workspace con el usuario como dueño (plan Gratis y billetera vacía). | ✅ existe | J3, B1 |
| GET | `/api/v1/workspaces/:id/` | Datos del workspace. | ✅ existe | H1 |
| PATCH | `/api/v1/workspaces/:id/` | Renombra el workspace (Dueño y Admin). | ✅ existe | H1, B1 |
| DELETE | `/api/v1/workspaces/:id/` | Borra el workspace. Solo el Dueño, escribiendo el nombre para confirmar. | ✅ existe | H1 |
| POST | `/api/v1/workspaces/:id/transfer/` | Transfiere el workspace a otro miembro activo. El dueño anterior queda como Admin. | ✅ existe | H1 |
| GET | `/api/v1/workspaces/:id/members/` | Miembros e invitaciones pendientes, con los lugares usados del plan. | ✅ existe | H2, D7, H1 |
| PATCH | `/api/v1/workspaces/:id/members/:memberId/` | Cambia el rol de un miembro. | ✅ existe | H2 |
| DELETE | `/api/v1/workspaces/:id/members/:memberId/` | Quita a un miembro o cancela una invitación pendiente. | ✅ existe | H2 |
| POST | `/api/v1/workspaces/:id/invitations/` | Invita por email con un rol. Crea WorkspaceMember en `pending` y manda el email. | ✅ existe | D7, H2 |
| POST | `/api/v1/workspaces/:id/invitations/:memberId/resend/` | Reenvía el email de una invitación pendiente, con un link nuevo. | ✅ existe | H2 |
| POST | `/api/v1/invitations/preview/` | Datos públicos de una invitación: quién invita, a qué workspace y con qué rol. Es una lectura: el POST solo lleva el token en el cuerpo. | ✅ existe | A5 |
| POST | `/api/v1/invitations/accept/` | Acepta la invitación del `token`. Sin cuenta: la crea con `name` y `password`. Con cuenta: basta con la sesión iniciada. | ✅ existe | A5 |
| GET | `/api/v1/plans/` | Planes activos y públicos, en orden, para Precios y Uso › Planes. | ✅ existe | A6, G3, D3 (diálogo), C1 |
| GET | `/api/v1/pricing/` | Valores de la fórmula de precios y los topes de subida, para estimar en el navegador. | ✅ existe | C1, A6, G3, G4, D2, D1 (diálogo) |
| POST | `/api/v1/pricing/estimate/` | Estimado del backend para una configuración: costo, descuento, saldo después y tiempo estimado. | ✅ existe | C1, D2, D4, D5 |
| GET | `/api/v1/subscription/` | Plan actual del workspace, su renovación y el cambio pendiente si lo hay. | ✅ existe | Barra, G1, G3, C1, E1, H2 |
| POST | `/api/v1/subscription/change/` | Cambia de plan. Todo otro plan pago se compra: se aplica al volver del checkout, cuando se confirma el pago. Un plan gratis, al fin del período. Mandar el plan actual cancela lo programado (builds viejos: «Seguir con …» usa `billing.cancelPending`). | ✅ existe | G3 |
| POST | `/api/v1/subscription/cancel-pending/` | «Seguir con …» en Planes: cancela el pago de plan y la bajada programada que la pantalla mostró. Nunca cambia el plan. | ✅ existe | G3 |
| GET | `/api/v1/wallet/` | Saldo disponible y reservado del workspace, con el detalle de lo reservado por proyecto. | ✅ existe | Barra, G1, C1, D2, G4, D1 (diálogo), D2 (diálogo) |
| GET | `/api/v1/wallet/usage/` | Consumo por día de un mes (solo lo cobrado), separado en proyectos, renders y SEO. El mes y los días son los de la zona horaria del workspace (America/Argentina/Buenos_Aires). | ✅ existe | G1 |
| GET | `/api/v1/transactions/` | Movimientos de la billetera, paginados, con filtro por tipo, mes y proyecto. `month=YYYY-MM` es el mes en la zona horaria del workspace (America/Argentina/Buenos_Aires). | ✅ existe | G2, D1f |
| GET | `/api/v1/transactions/export/` | Los mismos movimientos en CSV, como libro de la billetera: una fila por cada cambio del saldo, con su signo. Sus montos suman lo que hizo el saldo en el período exportado. | ✅ existe | G2 |
| GET | `/api/v1/token-packages/` | Los 3 paquetes fijos, el precio de la cantidad libre y la conversión de referencia. | ✅ existe | G4, D2 (diálogo) |
| POST | `/api/v1/token-purchases/` | Inicia una compra de tokens y devuelve la URL del checkout del proveedor de pagos. | ✅ existe | G4, D2 (diálogo) |
| GET | `/api/v1/token-purchases/:id/` | Estado de un pago: pendiente, acreditado o rechazado. Es una compra de tokens (`tokens` > 0) o el pago de una subida de plan (`plan_id`, `tokens` 0). | ✅ existe | G5 |
| POST | `/api/v1/token-purchases/:id/simulate/` | Solo desarrollo y demo: el checkout de prueba aprueba o rechaza un pago del proveedor simulado. | ✅ existe | Checkout de prueba (/dev/checkout) |
| POST | `/api/v1/projects/probe-link/` | Reconoce un link antes de crear el proyecto: de dónde es, su título y su duración. | ✅ existe | C1 |
| GET | `/api/v1/projects/` | Proyectos del workspace, del más nuevo al más viejo. | ✅ existe | B2, J1, B1 |
| POST | `/api/v1/projects/` | Crea un proyecto desde un archivo (multipart) o un link, reserva los tokens y arranca la ingesta. | ✅ existe | C1 |
| POST | `/api/v1/projects/from-prompt/` | Igual que crear, más `prompt`: la IA arma la configuración al iniciar la ingesta (queda en `metadata.pte`). | ✅ existe | C1 |
| GET | `/api/v1/projects/:id/` | Detalle del proyecto con el estado del pipeline, la metadata, la transcripción y sus clips. | ⚠️ existe en parte | D1, D1e, D1f, D3, D4, D5 |
| PATCH | `/api/v1/projects/:id/` | Renombra el proyecto o cambia su brand kit. Gratis: no renderiza ni reserva nada. | ✅ existe | B2, D1, D5 |
| DELETE | `/api/v1/projects/:id/` | Borra el proyecto con su video, sus clips y sus publicaciones programadas. No devuelve lo cobrado. | ✅ existe | B2, D1, D4 (diálogo) |
| GET | `/api/v1/projects/:id/paper-edit-data/` | Datos de la revisión: video proxy, transcripción, clips sugeridos y metadata. | ✅ existe | D2 |
| POST | `/api/v1/projects/:id/approve-paper-edit/` | Aprueba los segmentos elegidos, reserva el costo del render y lo despacha. | ✅ existe | D2 |
| POST | `/api/v1/projects/:id/redispatch/` | Vuelve a despachar el pipeline de un proyecto que falló, desde la última etapa terminada. Si lo que falta se había devuelto, lo reserva de nuevo por el mismo monto. | ✅ existe | D1 |
| POST | `/api/v1/projects/:id/rerender/` | Renderiza todos los clips de nuevo con otro estilo (layout, subtítulos). Cobra el render. | ✅ existe | D1, D4, D5 |
| POST | `/api/v1/projects/:id/render/stop/` | Detiene el render en curso: los clips que todavía están en cola no se renderizan ni se cobran; los que ya se están renderizando terminan y se cobran. | ✅ existe | D1, D3, D5 |
| GET | `/api/v1/projects/:id/activity/` | Quién hizo qué en el proyecto y sus movimientos de tokens, del más nuevo al más viejo. | ✅ existe | D1f |
| POST | `/api/v1/projects/:id/clips/download/` | Arma un .zip con los clips listos (todos, o los de `clip_ids`) y devuelve la URL temporal. | ✅ existe | D3 |
| GET | `/api/v1/clips/:id/` | Un clip con sus datos, sus capas y dónde está publicado. | ✅ existe | D4, E1 |
| PATCH | `/api/v1/clips/:id/` | Cambia el título o el recorte. No renderiza: para eso está `render`. | ✅ existe | D4, D3, D5 |
| DELETE | `/api/v1/clips/:id/` | Borra el clip y cancela sus publicaciones programadas. | ✅ existe | D3 |
| POST | `/api/v1/clips/:id/render/` | Vuelve a renderizar el clip con su recorte actual y la configuración del proyecto. Cobra por la duración del clip. | ✅ existe | D4, D5 |
| POST | `/api/v1/clips/:id/retry/` | Reintenta el render de un clip que falló. Cobra su render: su parte se devolvió cuando falló, así que el clip se paga una vez en total. | ✅ existe | D3 |
| GET | `/api/v1/clips/:id/download/` | Link de descarga firmado y temporal del clip renderizado. | ✅ existe | D3, D4, D5 |
| POST | `/api/v1/clips/:clipId/preview/` | Pide una vista previa gratis en 360p, o devuelve la que ya está en curso. Nunca reserva tokens. | ✅ existe | D2, D4 |
| GET | `/api/v1/clips/:clipId/preview/` | La vista previa vigente más nueva del clip. Se consulta cada 5 s hasta `ready` o `failed`. | ✅ existe | D2, D4 |
| GET | `/api/v1/brand-kits/` | Brand kits del workspace. | ✅ existe | F1, C1, B2, D5 |
| POST | `/api/v1/brand-kits/` | Crea un brand kit (multipart por las fuentes, el logo y los videos). | ✅ existe | F1, F2 |
| GET | `/api/v1/brand-kits/:id/` | Un brand kit. | ✅ existe | F2 |
| PATCH | `/api/v1/brand-kits/:id/` | Edita un brand kit. Con `is_default: true` pasa a ser el default del workspace. | ✅ existe | F1, F2 |
| DELETE | `/api/v1/brand-kits/:id/` | Borra un brand kit. Los proyectos que lo usaban quedan sin kit (SET_NULL). | ✅ existe | F1, F2 |
| POST | `/api/v1/brand-kits/:id/duplicate/` | Copia un brand kit con sus archivos ("Copia de …", "Copia 2 de …"). La copia nunca es default. | ✅ existe | F1 |
| GET | `/api/v1/social-accounts/` | Una entrada por red (TikTok, Instagram Reels, YouTube Shorts) con su estado y sus límites. | ✅ existe | H3, E1, B2 |
| POST | `/api/v1/social-accounts/connect/` | Devuelve la URL de la red (vía Ayrshare) para autorizar la cuenta en una ventana aparte. | ✅ existe | D6, H3, E1 |
| DELETE | `/api/v1/social-accounts/:platform/` | Desconecta la cuenta de una red. Las publicaciones programadas o en cola en esa red quedan en error. | ✅ existe | H3 |
| GET | `/api/v1/scheduled-posts/` | Publicaciones del workspace, ordenadas por `publish_at`, con filtros por estado, red, rango y clip. | ⚠️ existe en parte · hueco 8 | E2, D3, D4 (diálogo) |
| POST | `/api/v1/scheduled-posts/` | Publica ahora o programa un clip en una red. Con `draft: true` crea un borrador, que dispara la generación del texto con IA. | ✅ existe | E1 |
| POST | `/api/v1/scheduled-posts/bulk/` | Crea varias publicaciones juntas (varios clips, varias redes). Todo o nada. | ✅ existe | E1c |
| GET | `/api/v1/scheduled-posts/:id/` | Detalle de una publicación. Se consulta cada 5 s mientras está en cola o publicando. | ⚠️ existe en parte · hueco 8 | E2, E1 |
| PATCH | `/api/v1/scheduled-posts/:id/` | Edita el texto, reprograma, o publica un borrador (`publish_at`: fecha para programar, `null` para publicar ahora). Solo antes de `QUEUED`. | ✅ existe | E2 |
| POST | `/api/v1/scheduled-posts/:id/cancel/` | Cancela una publicación que todavía no salió. La borra. | ✅ existe | E2 |
| POST | `/api/v1/scheduled-posts/:id/retry/` | Reintenta una publicación que falló (también una trabada en `PROCESSING`). | ✅ existe | E2 |
| POST | `/api/v1/scheduled-posts/:id/regenerate-seo/` | Vuelve a generar el caption y los hashtags con IA. Responde con `seo_status: "pending"`; el texto anterior se conserva hasta que llega el nuevo. | ✅ existe | E1, E2 |
| GET | `/api/v1/notifications/` | Las últimas 20 notificaciones del usuario en el workspace y cuántas están sin leer. | ✅ existe | J2, Barra |
| POST | `/api/v1/notifications/:id/read/` | Marca una notificación como leída. | ✅ existe | J2 |
| POST | `/api/v1/notifications/read-all/` | Marca todas como leídas. | ✅ existe | J2 |
| GET | `/api/v1/status/` | Si la plataforma está en mantenimiento y hasta cuándo. | ✅ existe | K5 |

## Detalle por dominio

### Acceso

Contrato: `src/api/contracts/auth.ts` · Hooks: `src/api/hooks/auth.ts` · Mocks: `src/api/mocks/handlers/auth.ts`

#### `POST /api/token/`

Inicia sesión con email y contraseña; devuelve el par JWT.

| | |
|---|---|
| Id | `auth.login` |
| Backend | ✅ existe · `back/apps/users/views.py · LoginView (TokenObtainPairView de SimpleJWT, USERNAME_FIELD = email)` |
| Nota | El email entra con cualquier escritura de su dominio (mayúsculas, letras de ancho completo, Unicode o punycode); un dominio que no se puede codificar responde 401 como cualquier email sin cuenta. Sin Redis los límites siguen, contados por proceso. El 429 sale de 10 pedidos por minuto por IP, o de los intentos fallidos de la cuenta: 10 cada 15 minutos desde la misma IP y 100 por hora en total. Un login correcto los reinicia. `detail` dice en castellano cuánto esperar. Hoy no distingue la cuenta sin verificar (falta el 403 propuesto, hueco 1). |
| Sesión | Pública |
| Pedido | LoginRequest |
| Respuesta 200 | TokenPair |
| Errores | **401** Credenciales incorrectas. La UI muestra "El email o la contraseña no coinciden", sin decir cuál.<br>**403** Propuesto: `code: "email_not_verified"` cuando la cuenta no verificó el email. La UI lleva a A3.<br>**429** Demasiados intentos seguidos (throttle de DRF). La UI pide esperar y no borra lo escrito. |
| Pantallas | A1, D9 |

#### `POST /api/token/refresh/`

Renueva el token de acceso. El backend rota el refresh (ROTATE_REFRESH_TOKENS).

| | |
|---|---|
| Id | `auth.refresh` |
| Backend | ✅ existe · `back/apps/users/views.py · TokenRefreshThrottledView (TokenRefreshView); SIMPLE_JWT en backend/settings/base.py (acceso 25 min)` |
| Sesión | Pública |
| Pedido | { refresh: string } |
| Respuesta 200 | { access: string, refresh?: string } |
| Errores | **401** Refresh vencido, inválido o revocado (rotado, la contraseña cambió, o se cerró la sesión en todos los dispositivos: `code: "session_revoked"`, también cuando el token de acceso ya había vencido y el refresh es el primero en responder). Lo demás es `token_not_valid`. La UI abre el diálogo D9 (sesión vencida, o «Cerraste la sesión en todos tus dispositivos» con `session_revoked`).<br>**429** Más de 30 renovaciones por minuto desde la misma IP. |
| Pantallas | A1, D9 |

#### `POST /api/v1/auth/register/`

Crea la cuenta y manda el email de verificación.

| | |
|---|---|
| Id | `auth.register` |
| Backend | ✅ existe · `back/apps/users/views_auth.py · RegisterView (RegisterSerializer); el link: apps/users/email_verification.py · send_signup_verification` |
| Nota | Crea la cuenta sin verificar, su workspace con el plan por defecto (la señal de User con `create_owned_workspace`: billetera y el usuario como Admin activo; se llama "Espacio de <nombre>") y manda el link de A3 (`/verificar#token=…`, vence en 24 h; el token va en el fragmento, como el de recuperar y el de la invitación: el navegador no lo manda y no queda en el log de accesos del host web. La web lo lee, lo saca de la barra de direcciones y lo manda en el cuerpo de `auth.verifyEmail`. Un link ya enviado con `?token=` sigue sirviendo hasta vencer: la web lee los dos y prefiere el fragmento). El email se guarda normalizado (dominio en punycode y minúsculas): la respuesta trae el guardado. `signup_nonce` es de este navegador: la web lo guarda y lo manda con el link (`auth.verifyEmail`); el backend guarda solo su hash. Decir "email ya usado" permite averiguar qué emails tienen cuenta: el mapa (A2) lo pide así, y por eso el límite por IP. «Reenviar» de A3 espera 60 s desde el registro. Hasta verificar, el login igual entra (falta el 403 propuesto de `auth.login`). |
| Sesión | Pública |
| Pedido | RegisterRequest |
| Respuesta 201 | RegisterResponse |
| Errores | **400** Validación por campo, en castellano. Contraseña que no cumple las reglas (`password`, una frase por regla). `terms_accepted` falta o no es `true`. Dominio que no se puede codificar, o dirección que el servidor de email rechaza (en `email`). Email ya usado (con cualquier escritura de su dominio): `email: [{ message, code: "unique" }]`, que la UI muestra con un link a Iniciar sesión; llega solo cuando todo lo demás está bien, así un registro que no crearía nada no dice qué emails tienen cuenta. Se muestra debajo de cada campo.<br>**429** Más de 20 registros por hora desde la misma IP (`THROTTLE_REGISTER`). `detail` dice en castellano cuánto esperar.<br>**502** El servidor de email no aceptó el email de verificación. No se crea nada: se puede probar de nuevo. |
| Pantallas | A2, A5 |

#### `POST /api/v1/auth/verify-email/`

Verifica el email con el token del link. El de una cuenta nueva verifica e inicia la sesión en el navegador que se registró (`signup_nonce`) o con la sesión de esa cuenta; en otro no cambia nada. El de un cambio de email (I1) pide la sesión de esa cuenta. Nunca cambia la sesión por la de otra cuenta.

| | |
|---|---|
| Id | `auth.verifyEmail` |
| Backend | ✅ existe · `back/apps/users/views.py · VerifyEmailView; el token: apps/users/email_verification.py` |
| Nota | El token dice para qué es (cambio de email o registro). El de registro lo mandan `auth.register` y `auth.resendVerification`. Con el `signup_nonce` del registro (vale 24 h desde el registro) o con la sesión de esa cuenta, verifica, descarta un `pending_email` pedido antes y devuelve el par JWT. Si no, responde `{ signed_in: false }`, no cambia nada y el link sigue sirviendo: la UI guarda el link en `sessionStorage` (solo esa pestaña) y lleva a `/login?motivo=verificar&siguiente=/verificar` ("Iniciá sesión para terminar de verificar tu email"): el token nunca viaja en la query. Con la sesión, el mismo link verifica. Así, quien se registró con un email ajeno no consigue una cuenta verificada (`may_simulate` de los pagos simulados confía en `is_email_verified`) ni le inicia la sesión a su dueño: el dueño, que no sabe esa contraseña, entra recuperándola, lo que verifica el email y cierra las sesiones del ocupante. Por eso el login tiene que seguir dejando entrar a una cuenta sin verificar: el 403 propuesto de `auth.login` rompería este camino. El link de un cambio pasa `pending_email` a `email` y devuelve el par; deja de servir si el cambio se cancela. Los dos sirven una vez y vencen en 24 h. |
| Sesión | Pública (manda el token si hay sesión) |
| Pedido | VerifyEmailRequest |
| Respuesta 200 | VerifyEmailResult |
| Errores | **400** Token inválido, vencido, ya usado o cancelado, o un email pendiente con un dominio que no se puede codificar (error en `token`). La UI ofrece reenviar el email.<br>**403** `code: "other_account"`: hay una sesión de otra cuenta. `code: "login_required"`: el link de un cambio de email necesita la sesión de su cuenta. No se aplica nada; la UI muestra `detail` y, en el segundo caso, lleva a iniciar sesión y de vuelta al mismo link. |
| Pantallas | A3 |

#### `POST /api/v1/auth/verify-email/resend/`

Reenvía el email de verificación (una vez cada 60 s). Responde 204 exista o no el email y esté o no verificado, como recuperar contraseña.

| | |
|---|---|
| Id | `auth.resendVerification` |
| Backend | ✅ existe · `back/apps/users/views_auth.py · ResendVerificationView; el envío: apps/users/tasks.py · send_account_email` |
| Nota | Solo manda el email a una cuenta activa sin verificar. Lo manda el worker de Celery: puede tardar si la cola está ocupada. El pedido hace lo mismo con cuenta o sin ella (una consulta y una tarea), así la respuesta y su tiempo no dicen nada. |
| Sesión | Pública |
| Pedido | { email: string } |
| Respuesta 204 | NoContent |
| Errores | **400** El email falta o no tiene forma de email (la UI lo revisa antes).<br>**429** Se pidió hace menos de 60 s para ese email (o se registró hace menos de 60 s), exista o no la cuenta; o más de 20 emails por hora desde la misma IP, contando los de recuperar contraseña. `detail`: "Demasiados intentos. Probá de nuevo en N segundos." La UI deja el botón deshabilitado con la cuenta regresiva.<br>**502** La cola de emails no responde. Igual para cualquier email: no dice si tiene cuenta. |
| Pantallas | A3 |

#### `POST /api/v1/auth/password-reset/`

Pide el link para recuperar la contraseña. Siempre responde 204, exista o no el email.

| | |
|---|---|
| Id | `auth.requestPasswordReset` |
| Backend | ✅ existe · `back/apps/users/views_auth.py · PasswordResetView; el link: apps/users/email_verification.py · send_password_reset` |
| Nota | El link del email (N2) es `/recuperar#token=<token>&email=<email>`, en el fragmento: el navegador no lo manda, así no queda en los logs del host de la web. La pantalla lo lee de `location.hash` y lo saca de la URL. Con el email de la cuenta dice de quién es e inicia sesión después de guardar ("Guardar y entrar"). Vence en 24 h (`PASSWORD_RESET_TIMEOUT`), sirve una vez y deja de servir con cualquier cambio de contraseña. Una cuenta sin contraseña usable (login social) también lo recibe: así crea una. Lo manda el worker; el pedido hace lo mismo con cuenta o sin ella. |
| Sesión | Pública |
| Pedido | { email: string } |
| Respuesta 204 | NoContent |
| Errores | **400** El email falta o no tiene forma de email (la UI lo revisa antes).<br>**429** Se pidió hace menos de 60 s para ese email, exista o no la cuenta; o más de 20 emails por hora desde la misma IP, contando los de reenviar la verificación. La UI lo toma como enviado y muestra la espera.<br>**502** La cola de emails no responde. Igual para cualquier email. |
| Pantallas | A4, D9 |

#### `POST /api/v1/auth/password-reset/confirm/`

Define la contraseña nueva con el token del link. Responde 204 sin tokens: la UI inicia sesión con el email del link y la contraseña nueva.

| | |
|---|---|
| Id | `auth.confirmPasswordReset` |
| Backend | ✅ existe · `back/apps/users/views_auth.py · PasswordResetConfirmView (PasswordResetTokenGenerator de Django)` |
| Nota | Como `POST /me/password/`, cierra todas las sesiones de la cuenta (los tokens de la contraseña vieja dan 401). El link llegó al email de la cuenta, así que también la deja verificada y descarta lo que dejó quien tenía la contraseña antes: un `pending_email` y el `signup_nonce` del registro. |
| Sesión | Pública |
| Pedido | { token: string, password: string } |
| Respuesta 204 | NoContent |
| Errores | **400** Token inválido, vencido o ya usado (error en `token`: "El link no es válido o ya venció."), o contraseña que no cumple las reglas (error en `password`). El token se revisa primero.<br>**429** Más de 20 intentos por hora desde la misma IP. |
| Pantallas | A4 |

#### `POST /api/v1/auth/logout/`

Cierra la sesión: invalida el refresh. Con `all_devices`, todos los del usuario.

| | |
|---|---|
| Id | `auth.logout` |
| Backend | ✅ existe · `back/apps/users/views_auth.py · LogoutView; apps/users/tokens.py · revoke_sessions` |
| Nota | Pide la sesión (Bearer) y el refresh tiene que ser de esa misma cuenta. Un refresh ya revocado responde 204: si el token de acceso había vencido, el cliente renovó el par para mandar el pedido, y `useLogout` cierra después también el refresh nuevo. Con `all_devices` se revocan todos los refresh y también los tokens de acceso ya emitidos, en el momento: en otro dispositivo el próximo pedido da 401 `code: "session_revoked"`. |
| Sesión | JWT |
| Pedido | { refresh: string, all_devices?: boolean } |
| Respuesta 204 | NoContent |
| Errores | **400** `refresh` inválido, vencido, de otro tipo o de otra cuenta que la de la sesión. No se revoca nada.<br>**429** Más de 60 por hora para el mismo usuario. |
| Pantallas | I1, Barra |

### Usuario y perfil

Contrato: `src/api/contracts/users.ts` · Hooks: `src/api/hooks/users.ts` · Mocks: `src/api/mocks/handlers/users.ts`

#### `GET /api/v1/me/`

Perfil del usuario con sus workspaces, el rol en cada uno y el workspace activo.

| | |
|---|---|
| Id | `users.me` |
| Backend | ✅ existe · `back/apps/users/views.py · MeView.get (MeSerializer)` |
| Nota | `active_workspace_id` es el último workspace elegido (`User.last_workspace`) mientras el usuario siga siendo dueño o miembro activo; si no, el más antiguo propio. No lee `X-Workspace-Id`, así que un header viejo nunca da 404. `onboarding` sale del workspace activo; la red cuenta como conectada con el perfil de Ayrshare del workspace. |
| Sesión | JWT |
| Respuesta 200 | Me |
| Errores | **401** Sin sesión: el cliente renueva el token o abre D9. |
| Pantallas | Barra, B1, B2, J3, I1 |

#### `PATCH /api/v1/me/`

Actualiza nombre, email, tour, uso elegido en la bienvenida y workspace activo.

| | |
|---|---|
| Id | `users.updateMe` |
| Backend | ✅ existe · `back/apps/users/views.py · MeView.patch (UpdateMeSerializer); el link: apps/users/email_verification.py` |
| Nota | El backend normaliza el dominio (minúsculas, letras de ancho completo, Unicode a punycode): `ana@Mañana.com` vuelve en `pending_email` como `ana@xn--maana-pta.com`, y otra escritura de un email ya usado cuenta como usado. El email nuevo queda en `pending_email` y le llega un link a `/verificar#token=…&siguiente=/perfil` (en el fragmento, que no llega al log de accesos) que vence en 24 h; `auth.verifyEmail` lo aplica. |
| Sesión | JWT |
| Pedido | UpdateMeRequest |
| Respuesta 200 | Me |
| Errores | **400** Validación por campo: email ya usado, con un dominio que no se puede codificar ("El dominio del email no es válido. Revisá que esté bien escrito."), demasiado largo una vez codificado el dominio ("El email es demasiado largo. Probá con una dirección más corta.") o rechazado por el servidor de email (error en `email`), o `email` nuevo sin `current_password`, con una incorrecta o en una cuenta sin contraseña (error en `current_password`); `active_workspace_id` de un workspace donde no es miembro activo.<br>**429** Demasiados cambios de email seguidos (5 por hora). `detail` dice en castellano cuánto esperar.<br>**502** El servidor de email no aceptó el email de verificación: no se guardó nada. No es 503, que la UI lee como mantenimiento. |
| Pantallas | B1, B2, J3, I1 |

#### `POST /api/v1/me/password/`

Cambia la contraseña y cierra las demás sesiones. Responde un par JWT nuevo: el cliente lo guarda y sigue con sesión.

| | |
|---|---|
| Id | `users.changePassword` |
| Backend | ✅ existe · `back/apps/users/views.py · PasswordChangeView (PasswordChangeSerializer)` |
| Nota | Todos los tokens emitidos antes dejan de andar (CHECK_REVOKE_TOKEN y token_blacklist, apps/users/tokens.py). |
| Sesión | JWT |
| Pedido | { current_password: string, new_password: string } |
| Respuesta 200 | TokenPair |
| Errores | **400** Contraseña actual incorrecta o cuenta sin contraseña (`current_password`), o nueva débil (`new_password`). Los mensajes llegan en castellano.<br>**429** Demasiados intentos seguidos (5 por hora). `detail` dice en castellano cuánto esperar. |
| Pantallas | I1 |

#### `GET /api/v1/me/notification-preferences/`

Qué emails recibe el usuario, por tipo.

| | |
|---|---|
| Id | `users.notificationPreferences` |
| Backend | ✅ existe · `back/apps/users/views.py · NotificationPreferencesView.get (NotificationPreferencesSerializer)` |
| Sesión | JWT |
| Respuesta 200 | NotificationPreferences |
| Pantallas | I2 |

#### `PATCH /api/v1/me/notification-preferences/`

Prende o apaga los emails por tipo.

| | |
|---|---|
| Id | `users.updateNotificationPreferences` |
| Backend | ✅ existe · `back/apps/users/views.py · NotificationPreferencesView.patch (NotificationPreferencesSerializer)` |
| Sesión | JWT |
| Pedido | { project_ready?: boolean, render_finished?: boolean, project_failed?: boolean, post_failed?: boolean, low_balance?: boolean } |
| Respuesta 200 | NotificationPreferences |
| Pantallas | I2 |

### Workspaces, miembros e invitaciones

Contrato: `src/api/contracts/workspaces.ts` · Hooks: `src/api/hooks/workspaces.ts` · Mocks: `src/api/mocks/handlers/workspaces.ts`

#### `GET /api/v1/workspaces/`

Workspaces del usuario.

| | |
|---|---|
| Id | `workspaces.list` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceListView.get (WorkspaceSerializer)` |
| Nota | Los workspaces propios y los de una membresía activa, del más antiguo al más nuevo, con `role`. Una invitación pendiente no aparece. El selector (J3) usa la lista de `/me`; este listado es el recurso REST completo. |
| Sesión | JWT |
| Respuesta 200 | Workspace[] |
| Pantallas | J3 |

#### `POST /api/v1/workspaces/`

Crea un workspace con el usuario como dueño (plan Gratis y billetera vacía).

| | |
|---|---|
| Id | `workspaces.create` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceListView.post (apps/users/workspaces.py · create_owned_workspace)` |
| Nota | El mismo camino que el registro: plan `DEFAULT_PLAN_NAME` (Gratis; `subscription_plan: null` si ese plan no existe), billetera en 0 y el usuario como Admin activo además de dueño. El nombre se guarda sin espacios a los costados. Tope: 10 workspaces propios por usuario (`MAX_OWNED_WORKSPACES`) y un límite de intentos (`THROTTLE_WORKSPACE_CREATE`). |
| Sesión | JWT |
| Pedido | { name: string } |
| Respuesta 201 | Workspace |
| Errores | **400** Nombre vacío (o solo espacios) o de más de 100 caracteres: `{name: [mensaje]}`.<br>**409** El usuario ya es dueño de 10 workspaces (`code: "workspace_limit"`). Los workspaces ajenos donde es miembro no cuentan.<br>**429** Demasiadas creaciones seguidas (10 por hora por usuario; cuentan también los intentos rechazados). `detail` dice cuánto esperar. |
| Pantallas | J3, B1 |

#### `GET /api/v1/workspaces/:id/`

Datos del workspace.

| | |
|---|---|
| Id | `workspaces.detail` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceDetailView.get (WorkspaceDetailSerializer)` |
| Nota | Lo lee cualquier rol. Trae `role` y `admins`. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Respuesta 200 | Workspace |
| Errores | **404** El workspace no existe o el usuario no es dueño ni miembro activo (una invitación pendiente no alcanza). Mismo `detail` para todos los casos. |
| Pantallas | H1 |

#### `PATCH /api/v1/workspaces/:id/`

Renombra el workspace (Dueño y Admin).

| | |
|---|---|
| Id | `workspaces.update` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceDetailView.patch` |
| Nota | Solo cambia `name`. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Pedido | { name: string } |
| Respuesta 200 | Workspace |
| Errores | **400** Nombre vacío (o solo espacios) o de más de 100 caracteres: `{name: [mensaje]}`.<br>**403** El rol no puede renombrar (Editor, Lector). Solo `detail`, sin `code`.<br>**404** El workspace no existe o el usuario no es dueño ni miembro activo (una invitación pendiente no alcanza). Mismo `detail` para todos los casos. |
| Pantallas | H1, B1 |

#### `DELETE /api/v1/workspaces/:id/`

Borra el workspace. Solo el Dueño, escribiendo el nombre para confirmar.

| | |
|---|---|
| Id | `workspaces.delete` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceDetailView.delete` |
| Nota | Borra para siempre el workspace con sus proyectos, clips y publicaciones (las programadas que no salieron no se publican), brand kits, miembros e invitaciones, sus pagos ya liquidados, y la billetera, ya en cero, con sus movimientos. Las cuentas de los miembros no se tocan. No limpia los archivos en R2 ni el perfil de Ayrshare. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Pedido | { confirm_name: string } |
| Respuesta 204 | NoContent |
| Errores | **400** `confirm_name` falta o no es exactamente el nombre: `{confirm_name: [mensaje]}`.<br>**403** No es el Dueño. Solo `detail`, sin `code`.<br>**404** El workspace no existe o el usuario no es dueño ni miembro activo (una invitación pendiente no alcanza). Mismo `detail` para todos los casos.<br>**409** No se borra nada. Cuerpo `{error, code}`, y el `error` se muestra tal cual. Se revisan en este orden. `last_workspace`: es el único workspace del usuario (va primero porque esperar no lo resuelve). `project_processing`: hay un proyecto subido, en ingesta o renderizando (uno trabado se borra primero). `posts_in_flight`: hay una publicación saliendo (`PROCESSING` hace menos de 10 minutos) o en cola (`QUEUED` hasta 15 minutos después de su `publish_at`); una más vieja está trabada y no frena el borrado. `reservation_open`: hay tokens reservados sin liquidar. `payment_pending`: hay una compra de tokens o un pago de plan pendiente (con el checkout abierto o abriéndose); se resuelve cuando el proveedor lo liquida o cuando vence su checkout (`PAYMENTS_CHECKOUT_TTL_SECONDS`, 24 h por defecto). Una compra de tokens no se puede cancelar desde la web; un pago de plan sí, con «Seguir con …» en Planes (`billing.cancelPending`). El `error` es uno solo para los dos y dice pagarlo o esperar, con el plazo del setting. `balance_left`: queda saldo disponible (trae `available_balance`); los tokens nunca se borran. |
| Pantallas | H1 |

#### `POST /api/v1/workspaces/:id/transfer/`

Transfiere el workspace a otro miembro activo. El dueño anterior queda como Admin.

| | |
|---|---|
| Id | `workspaces.transfer` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceTransferView.post` |
| Nota | La respuesta trae `owner` nuevo y `role: "admin"` (el rol de quien transfirió). El plan, la billetera y los lugares no cambian. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Pedido | { new_owner_id: Id } |
| Respuesta 200 | Workspace |
| Errores | **400** `new_owner_id` no es un miembro activo (una invitación pendiente no alcanza) o es el propio Dueño: `{new_owner_id: [mensaje]}`. Con `detail`: el Dueño no tenía fila de miembro y no queda lugar en el plan para dejarlo como Admin.<br>**403** No es el Dueño. Solo `detail`, sin `code`.<br>**404** El workspace no existe o el usuario no es dueño ni miembro activo (una invitación pendiente no alcanza). Mismo `detail` para todos los casos. |
| Pantallas | H1 |

#### `GET /api/v1/workspaces/:id/members/`

Miembros e invitaciones pendientes, con los lugares usados del plan.

| | |
|---|---|
| Id | `workspaces.members` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceMembersView.get (MembersSerializer)` |
| Nota | Una fila por WorkspaceMember, de la más antigua a la más nueva; la del Dueño sale con `role: "owner"`. `seats_used` cuenta todas las filas, también las pendientes y la del Dueño. `max_members` es el límite que controla invitar (`seats.seat_limit`): el del plan, 1 si el workspace no tiene plan, o el del plan más chico mientras espera una bajada programada o un pago de plan; en esos dos casos `limited_by` dice cuál (`pending_plan` con su fecha, o `pending_payment`), y si no es null. En una invitación pendiente `user` es null (tenga o no cuenta ese email) y `email` es el invitado; `invited_by` es `{id, name}` de quien invitó, o null en las filas que nadie invitó. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Respuesta 200 | MembersResponse |
| Errores | **403** Solo Dueño y Admin ven la sección (para Editor y Lector no aparece). Solo `detail`, sin `code`.<br>**404** El workspace no existe o el usuario no es dueño ni miembro activo (una invitación pendiente no alcanza). Mismo `detail` para todos los casos. |
| Pantallas | H2, D7, H1 |

#### `PATCH /api/v1/workspaces/:id/members/:memberId/`

Cambia el rol de un miembro.

| | |
|---|---|
| Id | `workspaces.updateMember` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceMemberView.patch` |
| Nota | También cambia el rol de una invitación pendiente. Un Admin puede cambiar el rol de otro Admin y el suyo. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Pedido | { role: MemberRole } |
| Respuesta 200 | Member |
| Errores | **400** No se puede cambiar el rol del Dueño (solo deja de serlo al transferir), o `role` no es admin, editor ni viewer: `{role: [mensaje]}`.<br>**403** El rol no administra miembros. Solo `detail`, sin `code`.<br>**404** El workspace no existe para este usuario, o `memberId` no es una fila de ese workspace. |
| Pantallas | H2 |

#### `DELETE /api/v1/workspaces/:id/members/:memberId/`

Quita a un miembro o cancela una invitación pendiente.

| | |
|---|---|
| Id | `workspaces.removeMember` |
| Backend | ✅ existe · `back/apps/users/views_workspaces.py · WorkspaceMemberView.delete` |
| Nota | Borra la fila y libera su lugar del plan; quien fue quitado pasa a recibir 404 en ese workspace. Quitar una invitación pendiente mata su link. Un Admin puede quitarse a sí mismo. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Respuesta 204 | NoContent |
| Errores | **400** No se puede quitar al Dueño, lo pida un Admin o el propio Dueño (primero transfiere el workspace): `{detail}`.<br>**403** El rol no administra miembros: un Editor o un Lector tampoco puede quitarse a sí mismo. Solo `detail`, sin `code`.<br>**404** El workspace no existe para este usuario, o `memberId` no es una fila de ese workspace. |
| Pantallas | H2 |

#### `POST /api/v1/workspaces/:id/invitations/`

Invita por email con un rol. Crea WorkspaceMember en `pending` y manda el email.

| | |
|---|---|
| Id | `workspaces.invite` |
| Backend | ✅ existe · `back/apps/users/views_invitations.py · WorkspaceInvitationsView.post (InviteSerializer)` |
| Nota | Todos o ninguno. Cada email es una fila `pending` que ocupa un lugar del plan desde ese momento. Los emails vuelven normalizados (el dominio en minúsculas) y sin repetidos. La respuesta nunca dice si un email tiene cuenta: `user` es null. El email lleva un link a `/invitacion#token=…` (el token en el fragmento) que vence a los 7 días (`INVITATION_MAX_AGE_SECONDS`) y sirve una vez; no nombra al workspace ni a quien invita (eso lo muestra A5). Si la cola de emails está caída la invitación queda creada igual, y se manda con «Reenviar». El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Pedido | InviteRequest |
| Respuesta 201 | { invited: Member[] } |
| Errores | **400** `{emails: [oración]}`, siempre una lista plana con una sola oración: falta, alguno no es un email, son más de 10, o alguno ya es miembro o tiene una invitación pendiente (con cualquier mayúscula). `{role: [mensaje]}`: no es admin, editor ni viewer (nadie invita a un Dueño). No se invita a ninguno.<br>**403** Sin lugares en el plan (`{error, code: "seats_exceeded"}`: límite del plan, se resuelve subiendo de plan o quitando miembros; el mismo código en `billing.changePlan` es un 409 porque ahí lo que sobra son miembros). El `error` se muestra tal cual: nombra el plan, o el plan más chico de una bajada programada o de un pago en curso. O el rol no puede invitar (Editor, Lector): solo `detail`, sin `code`.<br>**404** El workspace no existe o el usuario no es dueño ni miembro activo. Mismo `detail` para todos los casos.<br>**429** Demasiadas invitaciones seguidas. Invitar y reenviar cuentan juntos: 30 por hora por usuario y 60 por hora por workspace, y por dirección 4 por hora desde este workspace (cancelar y volver a invitar también cuenta) y 10 por hora desde cualquier workspace. `detail` dice cuánto esperar. No queda ninguna invitación pendiente. |
| Pantallas | D7, H2 |

#### `POST /api/v1/workspaces/:id/invitations/:memberId/resend/`

Reenvía el email de una invitación pendiente, con un link nuevo.

| | |
|---|---|
| Id | `workspaces.resendInvitation` |
| Backend | ✅ existe · `back/apps/users/views_invitations.py · WorkspaceInvitationResendView.post` |
| Nota | El link anterior deja de servir en el momento, y el nuevo empieza su propio vencimiento. El rol se mira en el workspace de la ruta, nunca en el de `X-Workspace-Id`. |
| Sesión | JWT |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no administra miembros. Solo `detail`, sin `code`.<br>**404** La invitación ya se aceptó o se canceló, `memberId` no es de ese workspace, o el workspace no existe para este usuario.<br>**429** Demasiadas invitaciones seguidas, o demasiados emails a esa dirección: los mismos límites que invitar, que cuentan juntos. `detail` dice cuánto esperar. El link anterior sigue sirviendo.<br>**502** No se pudo encolar el email. El link anterior ya no sirve: se reintenta en unos minutos. |
| Pantallas | H2 |

#### `POST /api/v1/invitations/preview/`

Datos públicos de una invitación: quién invita, a qué workspace y con qué rol. Es una lectura: el POST solo lleva el token en el cuerpo.

| | |
|---|---|
| Id | `workspaces.invitation` |
| Backend | ✅ existe · `back/apps/users/views_invitations.py · InvitationView.post (InvitationPreviewSerializer)` |
| Nota | El token va en el cuerpo y nunca en la ruta: el logger de pedidos de Django y el log de acceso del servidor web escriben las rutas, y un token ahí sería un link que sirve a la vista de quien lee logs. El link del email es `/invitacion#token=…` (en el fragmento, que el navegador no manda). No lee la sesión ni cambia nada. `status` es siempre `pending`. `inviter_name` es el nombre de quien invitó, nunca su email. `has_account` dice si el email invitado ya tiene cuenta: solo lo ve quien tiene el link. |
| Sesión | Pública |
| Pedido | InvitationToken |
| Respuesta 200 | InvitationPreview |
| Errores | **404** El token no abre una invitación pendiente: falta, no existe, venció, ya se usó o se canceló. La misma respuesta para todos. La UI muestra "Esta invitación no existe o ya no sirve".<br>**429** Demasiados intentos desde la misma IP (60 por hora). `detail` dice cuánto esperar. |
| Pantallas | A5 |

#### `POST /api/v1/invitations/accept/`

Acepta la invitación del `token`. Sin cuenta: la crea con `name` y `password`. Con cuenta: basta con la sesión iniciada.

| | |
|---|---|
| Id | `workspaces.acceptInvitation` |
| Backend | ✅ existe · `back/apps/users/views_invitations.py · InvitationAcceptView.post (AcceptInvitationSerializer)` |
| Nota | El token va en el cuerpo, nunca en la ruta (ver `workspaces.invitation`). Con sesión solo se lee `token`, y la cuenta queda con el email verificado. Sin sesión crea la cuenta del email invitado ya verificada (el link llegó a esa casilla), con su workspace propio como en el registro, y devuelve `tokens`. La cuenta, su workspace y la membresía se guardan juntos o no se guarda nada. El link sirve una sola vez. |
| Sesión | Pública (manda el token si hay sesión) |
| Pedido | { token: string, name?: string, password?: string, terms_accepted?: boolean } |
| Respuesta 200 | { workspace_id: Id, tokens: TokenPair \\| null } |
| Errores | **400** Sin sesión, para crear la cuenta: falta `name` o `password`, la contraseña no cumple las reglas del registro (`{password: [oraciones]}`), o `terms_accepted` no es `true`. No se crea nada y el link sigue sirviendo.<br>**401** El email ya tiene cuenta y no hay sesión (`detail`): la UI pide iniciar sesión. Con sesión, el cliente manda el token (y lo renueva si hace falta); un token que no sirve también es 401.<br>**403** `{error, code: "invitation_email_mismatch"}`: la sesión es de una cuenta con otro email; la invitación solo la acepta la cuenta del email invitado. `{error, code: "seats_exceeded"}`: el plan se achicó después de invitar y ya no queda lugar.<br>**410** `{error, code: "invitation_invalid"}`: el token falta, no existe, venció, ya se usó o la invitación se canceló. La misma respuesta para todos.<br>**429** Demasiados intentos desde la misma IP (20 por hora), con sesión o sin ella. `detail` dice cuánto esperar. |
| Pantallas | A5 |

### Planes, billetera, movimientos, compras y precios

Contrato: `src/api/contracts/billing.ts` · Hooks: `src/api/hooks/billing.ts` · Mocks: `src/api/mocks/handlers/billing.ts`

#### `GET /api/v1/plans/`

Planes activos y públicos, en orden, para Precios y Uso › Planes.

| | |
|---|---|
| Id | `billing.plans` |
| Backend | ✅ existe · `back/apps/payments/views.py · PublicPlanListView + PublicPlanSerializer (apps/payments/serializers.py)` |
| Nota | Público, sin token. Lista los planes con `is_active` e `is_public` (los cuatro sembrados por las migraciones `payments` 0005, 0007 y 0009), ordenados por `sort_order`; un plan creado en el admin no sale hasta marcarlo público. `is_public` no viaja en la respuesta. Cache de 5 min que se borra cuando un cambio de plan hace commit. Un workspace nuevo empieza en Gratis (`DEFAULT_PLAN_NAME`). |
| Sesión | Pública |
| Respuesta 200 | Plan[] |
| Pantallas | A6, G3, D3 (diálogo), C1 |

#### `GET /api/v1/pricing/`

Valores de la fórmula de precios y los topes de subida, para estimar en el navegador.

| | |
|---|---|
| Id | `billing.pricing` |
| Backend | ✅ existe · `back/apps/payments/views.py · PricingView + services/estimate.py · pricing_values` |
| Nota | Público, sin token. Los valores de PricingEngine (apps/payments/services/pricing_engine.py), los topes de subida de apps/videos/serializers.py y los settings `AI_SINGLE_EDIT_MAX_DURATION_SECONDS`, `AI_UPLOAD_MAX_DURATION_SECONDS`, `AI_PROMPT_MAX_CHARS`, `TOKEN_PRICE_USD` y `AI_GUIDED_ZOOM_ENABLED` (`guided_zoom_enabled`: si se puede elegir el layout «Zoom guiado (IA)»). Los decimales llegan como texto (`"0.5"`). `clip_length_enabled` es el setting `AI_SELECTION_V2_ENABLED`: con `false` (el default) la web no ofrece «Duración de los clips». |
| Sesión | Pública |
| Respuesta 200 | Pricing |
| Pantallas | C1, A6, G3, G4, D2, D1 (diálogo) |

#### `POST /api/v1/pricing/estimate/`

Estimado del backend para una configuración: costo, descuento, saldo después y tiempo estimado.

| | |
|---|---|
| Id | `billing.estimate` |
| Backend | ✅ existe · `back/apps/payments/views.py · EstimateView + services/estimate.py · estimate` |
| Nota | El precio sale de la misma función que la creación (`price_new_project`, apps/videos/services/render_pricing.py): un archivo por sus segundos enteros con PricingEngine.calculate_render_cost y el plan del workspace; un link, precio fijo más el SEO con descuento. El brand kit no entra: el pedido no lo trae y la creación no lo cobra, así que el estimado es lo que reserva un proyecto con kit o sin él. `discount_amount` es base + adicionales − total (incluye el redondeo). No escribe nada: lo pide cualquier rol (`wallet.view`). `eta_seconds` es una parte fija más una parte por segundo de video, ajustadas a los tiempos por etapa de los últimos 50 proyectos de 30 días que llegaron a la revisión (`metadata.stage_durations`, sin los proyectos de ejemplo de la demo) y guardadas 5 minutos en el cache; mientras no hay ninguno usa los valores medidos (9 s + 0,07 s por segundo de video). Null para un link. 404 si el usuario no tiene workspace. |
| Sesión | JWT · `X-Workspace-Id` · se puede repetir (una respuesta perdida no deja nada para revisar) |
| Pedido | EstimateRequest |
| Respuesta 200 | Estimate |
| Errores | **400** Los mismos de la creación: un link en otra resolución que 720p (`{ error }`) y un archivo más largo que el tope de cualquier subida (`source_file`, el texto de `too_long`). Además, `duration_seconds` falta con `source: "file"`.<br>**403** El plan no permite la duración, la resolución o el SEO (`code`: `duration` \| `resolution` \| `seo`, con `limit` en los dos primeros). La UI abre D3. |
| Pantallas | C1, D2, D4, D5 |

#### `GET /api/v1/subscription/`

Plan actual del workspace, su renovación y el cambio pendiente si lo hay.

| | |
|---|---|
| Id | `billing.subscription` |
| Backend | ✅ existe · `back/apps/payments/views_subscription.py · SubscriptionView + SubscriptionSerializer (apps/payments/serializers_billing.py)` |
| Nota | Todos los roles. `renews_at` es el fin del período pagado con el checkout: un mes calendario desde que se confirmó el pago de la subida, contado en `WORKSPACE_TIME_ZONE` y anclado al día en que empezó (31 ene → 28 feb → 31 mar). Es null en un plan gratis y en uno asignado en el admin (una cortesía, que no vence). Todavía nada cobra la renovación (PAY-02): cuando el período termina, la tarea `apply_due_plan_changes` aplica la bajada programada o, sin ninguna, pasa el workspace al plan por defecto (`DEFAULT_PLAN_NAME`). Por eso `status` es siempre `active`. Un workspace sin plan muestra el plan por defecto. `pending_payment` es el pago de otro plan pago que espera su checkout (sin la URL), con `expires_at`: cuándo vence ese checkout (`PAYMENTS_CHECKOUT_TTL_SECONDS` desde que se abrió), o null mientras todavía se está abriendo. No aparece uno cuyo checkout venció, ni un intento cuya llamada al proveedor se perdió (sin checkout pasado el doble de `PAYMENTS_PROVIDER_TIMEOUT_SECONDS`). Planes lo cancela con «Seguir con …» (`billing.cancelPending` con su `id`). |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Subscription |
| Errores | **404** El workspace no tiene plan y tampoco existe el plan por defecto (`DEFAULT_PLAN_NAME`). |
| Pantallas | Barra, G1, G3, C1, E1, H2 |

#### `POST /api/v1/subscription/change/`

Cambia de plan. Todo otro plan pago se compra: se aplica al volver del checkout, cuando se confirma el pago. Un plan gratis, al fin del período. Mandar el plan actual cancela lo programado (builds viejos: «Seguir con …» usa `billing.cancelPending`).

| | |
|---|---|
| Id | `billing.changePlan` |
| Backend | ✅ existe · `back/apps/payments/views_subscription.py · ChangePlanView (apps/payments/services/subscriptions.py)` |
| Nota | Antes de PAY-02, todo otro plan pago es una compra, sea más caro, más barato o del mismo precio: `checkout_url` viene con valor, el plan no cambia todavía y el proveedor vuelve a `return_url` (por defecto `FRONTEND_URL/uso/planes`) con `compra=<id>`; al confirmarse el pago cambia el plan una sola vez, al momento, y empieza un período pagado de un mes propio. Sin prorrateo: se cobra el mes entero del plan nuevo y lo que quedaba del período actual se pierde. Así pagar una vez nunca deja un plan pago para siempre. Pedir otra vez el mismo plan devuelve el mismo checkout; elegir otro rechaza el pago que esperaba. Solo un plan gratis (como el de `DEFAULT_PLAN_NAME`) se programa para el fin del período pagado (`applied: "period_end"`); sin período pagado se aplica al momento (`applied: "now"`). La web dice «Subir» o «Bajar» por `sort_order` (un check de Django, `payments.W002`, avisa si el orden de los planes públicos no sigue al precio) y avisa que un plan pago se paga y se aplica al momento. Mientras una bajada espera, o mientras un pago de plan espera su checkout, invitar a más gente que la que entra en ese plan se rechaza. La tarea `apply_due_plan_changes` (Celery Beat, cada 15 min) aplica las bajadas que vencieron y, si el período terminó sin nada programado, pasa al plan por defecto. Con `plan_id` igual al plan actual cancela la bajada programada y el pago de plan que esperaba su checkout (`applied: "now"`), para builds viejos de la web: «Seguir con …» usa `billing.cancelPending`, porque una pantalla vieja mandaría un plan que ya no es el actual y eso abre un cambio de verdad (una bajada programada o un checkout nuevo). Un checkout que nadie paga vence a las 24 h de abierto (`PAYMENTS_CHECKOUT_TTL_SECONDS`): la tarea lo rechaza («El checkout venció sin que se pagara.») y lo cierra en el proveedor, y deja de limitar las invitaciones; pedir ese plan después abre otro checkout. El mock aplica todo plan pago al momento salvo en el escenario «Plan con checkout». |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | { plan_id: Id, return_url?: string } |
| Respuesta 200 | { applied: "now" \\| "period_end", checkout_url: string \\| null, subscription: Subscription } |
| Errores | **400** Ya es el plan actual y no hay nada programado ni esperando su pago (`{ error: "Ya es tu plan actual.", code: "nothing_to_cancel", plan_id: ["Ya es tu plan actual."] }`: el `plan_id` queda para builds de la web anteriores al `code`), o `return_url` no es una página de la app o pasa de 600 caracteres.<br>**403** El rol no puede cambiar el plan (solo Dueño y Admin).<br>**404** El plan no existe, está inactivo o no es público (`{ detail: "El plan no existe." }`), o el workspace se borró mientras el pedido esperaba su turno (el `detail` del workspace inexistente; no cambia nada).<br>**409** Cambiar a un plan con menos lugares que los que el workspace ocupa hoy, contando invitaciones pendientes (`code: "seats_exceeded"`, con `seats_used` y `max_members`). No se programa nada: primero hay que quitar miembros. Es un 409 porque lo impide el estado del workspace; el mismo código en `workspaces.invite` es un 403 de límite de plan, que se resuelve subiendo de plan. También 409 `code: "checkout_in_progress"`: el mismo pago todavía está abriendo su checkout (un doble envío); se reintenta en unos segundos y nada se rechaza (un intento cuyo checkout nunca abrió deja de bloquear pasado el doble de `PAYMENTS_PROVIDER_TIMEOUT_SECONDS` desde que empezó su llamada al proveedor). Y 409 `code: "plan_change_superseded"`: mientras se abría el pago se eligió otro plan (o seguir con el actual); nunca se devuelve el checkout de otro plan.<br>**501** Pasar a otro plan pago sin proveedor de pagos configurado (`code: "payments_unavailable"`). No cambia nada. No es 503: el 503 queda para el mantenimiento (K5).<br>**502** El proveedor no abrió el checkout (`code: "checkout_failed"`). No se cobró nada. |
| Pantallas | G3 |

#### `POST /api/v1/subscription/cancel-pending/`

«Seguir con …» en Planes: cancela el pago de plan y la bajada programada que la pantalla mostró. Nunca cambia el plan.

| | |
|---|---|
| Id | `billing.cancelPending` |
| Backend | ✅ existe · `back/apps/payments/views_subscription.py · CancelPendingChangeView (apps/payments/services/subscriptions.py · cancel_pending_change)` |
| Nota | Decide con la fila del workspace bloqueada y después la del pago, en el orden de la liquidación (`settle_payment`): un «Seguir con …» que corre contra la aprobación del mismo pago termina en un solo estado. Si gana la cancelación, el pago queda rechazado («Elegiste seguir con tu plan antes de pagar este.»), se cierra su checkout y una aprobación tardía no cambia nada (`payment.late_paid`); si gana la aprobación, el plan ya es otro y la cancelación responde `plan_changed`. Un pago que no se mostró pero cuyo checkout venció o se perdió no frena la cancelación: la pantalla nunca lo muestra. Si de lo que mostró solo queda una parte (el pago se rechazó en otro lado y la bajada sigue), cancela esa parte. Responde la suscripción como queda. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | { current_plan_id: Id, payment_id?: Id, pending_plan_id?: Id } |
| Respuesta 200 | { subscription: Subscription } |
| Errores | **400** Falta `current_plan_id`, un id no es válido, o no vino ni `payment_id` ni `pending_plan_id` (`non_field_errors`).<br>**403** El rol no puede cambiar el plan (solo Dueño y Admin).<br>**404** El workspace se borró mientras el pedido esperaba su turno. No cambia nada.<br>**409** No cambia nada; cuerpo `{ error, code }`. `code: "plan_changed"`: el plan actual ya no es `current_plan_id` (el pago se aprobó en otra pestaña o lo confirmó el proveedor, se aplicó la bajada, lo cambió el admin); el `error` nombra el plan de ahora y la pantalla lo muestra y relee la facturación. `code: "pending_changed"`: espera algo que la pantalla no mostró (otro pago de plan, una bajada a otro plan); la pantalla muestra el `error` y relee. `code: "nothing_to_cancel"`: ya no espera nada de lo que mostró (se rechazó, venció o se canceló en otro lado); la persona ya tiene lo que pedía, así que la pantalla relee sin avisar. |
| Pantallas | G3 |

#### `GET /api/v1/wallet/`

Saldo disponible y reservado del workspace, con el detalle de lo reservado por proyecto.

| | |
|---|---|
| Id | `billing.wallet` |
| Backend | ✅ existe · `back/apps/payments/views.py · WalletView` |
| Nota | Los saldos con sus diez decimales, como texto. `reservations` tiene una fila por reserva abierta (no una suma por proyecto), con el proyecto que paga (`Transaction.project`, migración 0015 de payments; null en una reserva vieja que la 0016 no pudo vincular). `spent_this_month` y el mes van en `WORKSPACE_TIME_ZONE` (America/Argentina/Buenos_Aires) y cuentan por cuándo se cobró (`settled_at`). Lo ven todos los roles (`wallet.view`). 404 si el usuario no tiene workspace. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Wallet |
| Pantallas | Barra, G1, C1, D2, G4, D1 (diálogo), D2 (diálogo) |

#### `GET /api/v1/wallet/usage/`

Consumo por día de un mes (solo lo cobrado), separado en proyectos, renders y SEO. El mes y los días son los de la zona horaria del workspace (America/Argentina/Buenos_Aires).

| | |
|---|---|
| Id | `billing.usage` |
| Backend | ✅ existe · `back/apps/payments/views.py · WalletUsageView + services/movements.py · usage` |
| Nota | Todos los días del mes (sin `month`, el actual), en orden. Suma los SPEND + COMPLETED por el día en que se cobraron (`settled_at`, o `created_at` en filas viejas): un cobro parcial cuenta lo cobrado. Columnas por `Transaction.category`: `render` en `renders`, `seo` en `seo` y el resto en `projects`. Hoy nada escribe `seo`: el SEO se cobra dentro de la creación, así que cae en `projects` y la columna llega en 0. |
| Sesión | JWT · `X-Workspace-Id` |
| Query | { month?: string } |
| Respuesta 200 | UsageDay[] |
| Errores | **400** `month` no es `AAAA-MM` (`{ month: ["Mandá el mes como AAAA-MM."] }`).<br>**403** Solo Dueño y Admin. |
| Pantallas | G1 |

#### `GET /api/v1/transactions/`

Movimientos de la billetera, paginados, con filtro por tipo, mes y proyecto. `month=YYYY-MM` es el mes en la zona horaria del workspace (America/Argentina/Buenos_Aires).

| | |
|---|---|
| Id | `billing.transactions` |
| Backend | ✅ existe · `back/apps/payments/views.py · TransactionListView + TransactionSerializer (apps/payments/serializers.py) + services/movements.py` |
| Nota | Una fila por transacción, de la más nueva a la más vieja por cuándo movió el saldo por última vez (`settled_at ?? created_at`); `month` y `totals` usan la misma fecha, así que un cobro es del mes en que se cobró, como en `billing.usage`. `page_size` hasta 100 (25 por defecto). `kind` sale de tipo + estado; una fila sin `kind` no movió el saldo y no sale (una compra que falló). Un cobro parcial (`commit_partial_reservation`) deja el SPEND en lo cobrado (`amount`) con lo reservado en `reserved_amount`, sin otra fila para lo devuelto: `totals.released` lo suma y lo cuenta en `partial_count`. Una reserva que se cae queda SPEND + FAILED (`kind: "released"`, «Devuelto», con su proyecto). Cada reserva queda vinculada a su proyecto con `category` desde que se reserva (`reserve_funds`, `project` y `category`); las viejas, por la migración 0016 de payments. Un proyecto borrado deja `project` en null. DEPOSIT llega con las compras (PAY-02) y REFUND no lo escribe nada todavía. Cuatro consultas por página (la billetera, los totales, la cantidad y las filas), sea cual sea su tamaño. |
| Sesión | JWT · `X-Workspace-Id` |
| Query | TransactionsQuery |
| Respuesta 200 | { count: number, next: string \\| null, previous: string \\| null, results: Transaction[], totals: { [clave]: TransactionKindTotal } } |
| Errores | **400** `kind`, `month` o `project` no son válidos (errores por campo).<br>**403** Solo Dueño y Admin, también con `project` (Editor y Lector ven únicamente el saldo).<br>**404** La página no existe (`detail: "Página inválida."`). |
| Pantallas | G2, D1f |

#### `GET /api/v1/transactions/export/`

Los mismos movimientos en CSV, como libro de la billetera: una fila por cada cambio del saldo, con su signo. Sus montos suman lo que hizo el saldo en el período exportado.

| | |
|---|---|
| Id | `billing.exportTransactions` |
| Backend | ✅ existe · `back/apps/payments/views.py · TransactionExportView + services/movements.py · ledger, csv_text` |
| Nota | Columnas `fecha,concepto,proyecto,tipo,monto,estado,transaccion`. Cada SPEND es su reserva (`Reserva`, −`reserved_amount`, en `created_at`) y, si volvió algo, su devolución (`Devuelto`, +lo devuelto: todo en una reserva que se cayó, `reserved_amount − amount` en un cobro parcial, en `settled_at`); una compra es `Compra` y un REFUND `Devolución`, con su monto. Un cobro entero no agrega fila: ya se descontó al reservar. Una compra pendiente no movió el saldo y no sale. Con `month`, solo los cambios de ese mes; `kind` y `project` eligen las transacciones como en la lista. `estado` es el tipo de la transacción hoy («Cobrado», «Devuelto»…) y `transaccion` su id, que une una reserva con su devolución. La fecha va en ISO con la zona del workspace y el monto exacto (dos decimales si alcanzan, si no todos). Un texto que empieza con `=`, `+`, `-` o `@` lleva un apóstrofo adelante, para que una planilla no lo ejecute. Toda la historia, sin páginas. |
| Sesión | JWT · `X-Workspace-Id` |
| Query | { kind?: TransactionKind, month?: string, project?: Id } |
| Respuesta 200 | texto (CSV) |
| Errores | **400** `kind`, `month` o `project` no son válidos (errores por campo).<br>**403** Solo Dueño y Admin. |
| Pantallas | G2 |

#### `GET /api/v1/token-packages/`

Los 3 paquetes fijos, el precio de la cantidad libre y la conversión de referencia.

| | |
|---|---|
| Id | `billing.tokenPackages` |
| Backend | ✅ existe · `back/apps/payments/views_purchases.py · TokenPackagesView (apps/payments/services/token_packages.py)` |
| Nota | Todos los roles. El precio de un paquete sale de sus tokens y su descuento sobre `TOKEN_PRICE_USD` (0,01 USD por token, el mismo de `billing.pricing`). La conversión es de referencia (`PAYMENTS_LOCAL_CURRENCY`, `PAYMENTS_USD_TO_LOCAL_RATE`): todo pago es en USD. La cantidad libre va de 100 a 1.000.000 tokens. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | TokenPackages |
| Pantallas | G4, D2 (diálogo) |

#### `POST /api/v1/token-purchases/`

Inicia una compra de tokens y devuelve la URL del checkout del proveedor de pagos.

| | |
|---|---|
| Id | `billing.createPurchase` |
| Backend | ✅ existe · `back/apps/payments/views_purchases.py · TokenPurchaseCreateView + PaymentSerializer (apps/payments/serializers_billing.py)` |
| Nota | El proveedor es `PAYMENTS_PROVIDER`. Con `simulated` (desarrollo, y en una demo con `PAYMENTS_ALLOW_SIMULATED`) `checkout_url` es `/dev/checkout?compra=<id>&volver=<return_url>` en el origen de `return_url`, y esa página decide con `billing.simulatePurchase`. Sin proveedor, 501. La `Idempotency-Key` vale por workspace: repetida, responde la compra que ya empezó, con el mismo 201. Si el checkout no se abrió (502), o el intento quedó sin checkout más del doble de `PAYMENTS_PROVIDER_TIMEOUT_SECONDS` desde que empezó su llamada al proveedor (el proceso murió en esa llamada), la clave queda libre y el reintento con la misma clave es un intento nuevo; la tarea de beat también los rechaza. Un checkout que nadie paga vence a las 24 h de abierto (`PAYMENTS_CHECKOUT_TTL_SECONDS`): queda rechazado, con su clave, y repetirla responde esa compra rechazada. |
| Sesión | JWT · `X-Workspace-Id` · `Idempotency-Key` (una por envío; se repite al reintentar) |
| Pedido | { package_id?: string, custom_tokens?: number, return_url: string } |
| Respuesta 201 | TokenPurchase |
| Errores | **400** Cantidad por debajo del mínimo o por encima del máximo (1.000.000), paquete inexistente, o `return_url` que no es una página de la app o pasa de 600 caracteres.<br>**403** El rol no puede comprar (solo Dueño y Admin).<br>**404** El workspace se borró mientras el pedido esperaba su turno: no se escribe nada (el `detail` del workspace inexistente).<br>**409** La `Idempotency-Key` ya empezó otra compra (`code: "idempotency_key_reused"`), o la compra que empezó todavía está abriendo su checkout (`code: "purchase_in_progress"`: se reintenta en unos segundos).<br>**501** No hay proveedor de pagos configurado (`code: "payments_unavailable"`). No se crea nada. No es 503: el 503 queda para el mantenimiento (K5).<br>**502** El proveedor no abrió el checkout (`code: "checkout_failed"`). No se cobró nada. |
| Pantallas | G4, D2 (diálogo) |

#### `GET /api/v1/token-purchases/:id/`

Estado de un pago: pendiente, acreditado o rechazado. Es una compra de tokens (`tokens` > 0) o el pago de una subida de plan (`plan_id`, `tokens` 0).

| | |
|---|---|
| Id | `billing.purchase` |
| Backend | ✅ existe · `back/apps/payments/views_purchases.py · TokenPurchaseDetailView + PaymentSerializer (apps/payments/serializers_billing.py)` |
| Nota | La confirmación del proveedor (o `billing.simulatePurchase`) acredita una sola vez: un DEPOSIT COMPLETED de los tokens en la billetera, con `category: "purchase"` y «Compra de 1.000 tokens». La pantalla consulta cada 5 s mientras está pendiente. `plan_id` viene siempre (null en una compra de tokens). `balance_after` llega con 10 decimales, como el saldo. Un pago que el proveedor confirma después de rechazado (reemplazado, cancelado, vencido o con el checkout fallido) no cambia nada: queda en el log como `payment.late_paid` para devolverlo a mano. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Payment |
| Errores | **403** El rol no puede ver pagos (solo Dueño y Admin).<br>**404** La compra no existe en este workspace. |
| Pantallas | G5 |

#### `POST /api/v1/token-purchases/:id/simulate/`

Solo desarrollo y demo: el checkout de prueba aprueba o rechaza un pago del proveedor simulado.

| | |
|---|---|
| Id | `billing.simulatePurchase` |
| Backend | ✅ existe · `back/apps/payments/views_purchases.py · SimulatePaymentView` |
| Nota | Liquida el pago en el momento, como lo haría el webhook de un proveedor real, y responde el pago ya liquidado. Uno ya liquidado se responde como está: aprobar dos veces acredita una sola. Lo llama `/dev/checkout` cuando `billing` va al backend; en el modo mock la página decide en la base simulada y el pago se liquida unos segundos después de volver, como un webhook. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | { approved: boolean } |
| Respuesta 200 | Payment |
| Errores | **403** El rol no puede pagar (solo Dueño y Admin).<br>**404** El pago no existe en este workspace, no es del proveedor simulado, o el proveedor simulado está apagado (sin `PAYMENTS_PROVIDER=simulated`, o sin `DEBUG` ni `PAYMENTS_ALLOW_SIMULATED`): fuera de desarrollo y demos el endpoint no existe. Sin `DEBUG`, también para quien no es staff ni tiene un email verificado de `PAYMENTS_SIMULATE_ALLOWED_EMAILS`. |
| Pantallas | Checkout de prueba (/dev/checkout) |

### Proyectos

Contrato: `src/api/contracts/projects.ts` · Hooks: `src/api/hooks/projects.ts` · Mocks: `src/api/mocks/handlers/projects.ts`

#### `POST /api/v1/projects/probe-link/`

Reconoce un link antes de crear el proyecto: de dónde es, su título y su duración.

| | |
|---|---|
| Id | `projects.probeLink` |
| Backend | ✅ existe · `back/apps/videos/views_project_data.py · ProbeLinkView + services/link_probe.py · probe_link` |
| Nota | Hosts admitidos, exactos: youtube.com (y www, m, music), youtu.be, vimeo.com (y www, player), twitch.tv (y www, m, clips, player) y drive.google.com (`LINK_HOSTS` de services/link_validation.py, los mismos que crear un proyecto y la descarga del worker). Antes de consultar nada rechaza otros esquemas, IPs, otros subdominios, usuario en la URL, puertos raros, hosts que resuelven a direcciones privadas y links que no nombran un solo video. yt-dlp lee solo los datos con los extractores de esos sitios (services/ytdlp_safe.py), sin pedidos ni redirecciones a direcciones no públicas, en un proceso aparte con entorno mínimo que se corta entero a los 25 s. `video_url` vuelve como la URL del video (`watch?v=<id>` en YouTube) y es la que hay que mandar al crear. Crear no exige el probe: la duración del plan vale igual en la descarga, y un video más largo hace fallar el proyecto con `LinkTooLongError` y la devolución de la reserva. Si además pasa las 3 h que procesa la app con cualquier plan (`AI_UPLOAD_MAX_DURATION_SECONDS`), el código es `LinkTooLongForAppError`: no es culpa del plan. El probe decide con la misma regla (`link_too_long_error` de tasks/shared.py), por la duración del video: más de 3 h es 400 `duration_app` con cualquier plan; dentro de las 3 h y más que el plan, 403 `duration`. Un link leído se guarda 10 min en la caché. |
| Sesión | JWT · `X-Workspace-Id` · se puede repetir (una respuesta perdida no deja nada para revisar) |
| Pedido | { video_url: string } |
| Respuesta 200 | LinkProbe |
| Errores | **400** El link no es una URL web (`code: "invalid"`), no es de un sitio soportado, es una IP o una dirección interna, o es una lista, un canal o un vivo (`code: "unsupported"`), o no se puede bajar: privado, borrado o con restricción (`code: "unavailable"`), o dura más que el máximo de la app, 3 h, con cualquier plan: ningún plan lo aceptaría (`code: "duration_app"`, `limit` en segundos, 10800). Decide la duración del video, no qué tope es menor: con Gratis, un video de 4 h también es `duration_app`. La UI lo dice junto al campo, sin ofrecer planes. Sin `video_url`: `{ video_url: [...] }`.<br>**403** La duración supera el plan pero no las 3 h de la app: otro plan la permite (`code: "duration"`, `limit` en segundos). La UI lo muestra junto al campo, con link a Planes. También el Lector (`{ detail }`): revisar un link es parte de crear.<br>**404** El workspace de `X-Workspace-Id` no es del usuario.<br>**429** Más de 20 links por minuto del mismo usuario.<br>**502** El sitio del video respondió con un error o no se encontró su dirección (`code: "provider_error"`).<br>**503** La herramienta que lee los links no está disponible (`code: "unavailable_tool"`).<br>**504** El sitio tardó más de 25 s (`code: "timeout"`). |
| Pantallas | C1 |

#### `GET /api/v1/projects/`

Proyectos del workspace, del más nuevo al más viejo.

| | |
|---|---|
| Id | `projects.list` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.list + ProjectPagination + ProjectsQuerySerializer + VideoProjectListSerializer` |
| Nota | Solo los proyectos del workspace activo (`X-Workspace-Id`; 404 si el usuario no es miembro activo). Páginas de 25 (`page_size` hasta 100). `status_group` agrupa los estados como los filtros de B2: `in_progress` (uploaded, ingesting, rendering), `to_review` (awaiting_approval), `ready` (completed, partial) y `failed`. `search` busca en el título sin distinguir mayúsculas. `status_counts` cuenta cada filtro con la misma búsqueda, sin importar el filtro ni la página pedidos. Cada fila es el proyecto sin `transcript_data`, `ai_rationale_log` ni `metadata.full_text`, `metadata.render_outcomes` y `metadata.clip_render_scope` (`ProjectListItem`): esos van solo en `GET /projects/:id/`. Las consultas a la base no crecen con la página. De los campos extra del proyecto solo falta `duration_seconds`: la pantalla lee la duración de `metadata`. |
| Sesión | JWT · `X-Workspace-Id` |
| Query | ProjectsQuery |
| Respuesta 200 | ProjectsResponse |
| Errores | **400** Un `status_group` o un `ordering` que no existe, o una búsqueda con un carácter nulo: `{ campo: [mensaje] }`.<br>**404** Una página que no existe: `{ detail: "Página inválida." }`. B2 retrocede hasta una que exista. |
| Pantallas | B2, J1, B1 |

#### `POST /api/v1/projects/`

Crea un proyecto desde un archivo (multipart) o un link, reserva los tokens y arranca la ingesta.

| | |
|---|---|
| Id | `projects.create` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.create + VideoProjectSerializer.create/validate` |
| Nota | El código de InvalidUploadError no llega en el cuerpo (DRF solo manda el mensaje); el 403 trae un texto en inglés sin código. Desde el PR #125 el proyecto se crea en el workspace de `X-Workspace-Id` y se aplica el rol (el Lector recibe 403 `{ detail }` en español). |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido (multipart) | CreateProjectRequest |
| Respuesta 201 | CreateProjectResponse |
| Errores | **400** Validación. En `source_file` llega el mensaje de InvalidUploadError; la UI lo traduce por código (propuesto: `{message, code}`) o por el texto. `project_type` para video completo con link o de más de 10 min. Link con resolución distinta de 720p. En `video_url`, un link que no es de un host admitido, que apunta a una IP o una dirección interna, o que no nombra un solo video (una lista, un canal): las mismas reglas que `probe-link`. Se guarda la URL del video (`watch?v=<id>` en YouTube).<br>**402** Saldo insuficiente: `{ error, required }`. La UI abre el diálogo D2.<br>**403** El plan no lo permite (duración, resolución o SEO). La UI abre el diálogo D3.<br>**413** El archivo pesa más que `MAX_UPLOAD_BYTES` (2 GB, el `upload_max_size_bytes` de `GET /pricing/`): `{ error, code: "file_too_large", limit_bytes }`. El backend lo responde antes de leer el cuerpo (por el Content-Length) o al validar el archivo, antes de ffprobe, del storage y de la reserva: no se crea ni se reserva nada. Un proxy adelante puede responder su propio 413, sin ese cuerpo. La web revisa el peso antes de subir; si igual llega un 413, lo muestra junto al archivo.<br>**503** No se pudo encolar la ingesta (broker caído): `{ error, code: "IngestionNotQueued", project_id, refunded }`. Con `refunded: true` el proyecto queda `failed` con ese `pipeline_error_code` y la reserva ya volvió; con `false` no se pudo escribir y el proyecto sigue en `uploaded` con la reserva. La UI muestra el genérico de 5xx. |
| Pantallas | C1 |

#### `POST /api/v1/projects/from-prompt/`

Igual que crear, más `prompt`: la IA arma la configuración al iniciar la ingesta (queda en `metadata.pte`).

| | |
|---|---|
| Id | `projects.createFromPrompt` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.from_prompt` |
| Nota | `add_subtitles` es opcional y «no enviado» es un caso propio (`_NotSentBooleanField`, PR #121): al crear queda en true y al editar no cambia. Así el texto puede apagar los subtítulos; si el campo viaja, cuenta como elegido a mano y le gana al texto. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido (multipart) | CreateFromPromptRequest |
| Respuesta 201 | CreateFromPromptResponse |
| Errores | **400** `prompt` vacío ("Contanos qué querés") o más largo que el máximo; más las validaciones de crear.<br>**402** Saldo insuficiente: `{ error, required }`. La UI abre el diálogo D2.<br>**403** El plan no lo permite (duración, resolución o SEO). La UI abre el diálogo D3.<br>**413** El archivo pesa más que `MAX_UPLOAD_BYTES` (2 GB, el `upload_max_size_bytes` de `GET /pricing/`): `{ error, code: "file_too_large", limit_bytes }`. El backend lo responde antes de leer el cuerpo (por el Content-Length) o al validar el archivo, antes de ffprobe, del storage y de la reserva: no se crea ni se reserva nada. Un proxy adelante puede responder su propio 413, sin ese cuerpo. La web revisa el peso antes de subir; si igual llega un 413, lo muestra junto al archivo.<br>**503** No se pudo encolar la ingesta (broker caído): `{ error, code: "IngestionNotQueued", project_id, refunded }`. Con `refunded: true` el proyecto queda `failed` con ese `pipeline_error_code` y la reserva ya volvió; con `false` no se pudo escribir y el proyecto sigue en `uploaded` con la reserva. La UI muestra el genérico de 5xx. |
| Pantallas | C1 |

#### `GET /api/v1/projects/:id/`

Detalle del proyecto con el estado del pipeline, la metadata, la transcripción y sus clips.

| | |
|---|---|
| Id | `projects.detail` |
| Backend | ⚠️ existe en parte · `back/apps/videos/views.py · VideoProjectViewSet.retrieve + VideoProjectSerializer` |
| Nota | Trae `cost` (la reserva de creación: reservado, cobrado o devuelto), `stage_timings` (las etapas terminadas, con `started_at` y `finished_at` en `null` en las que terminaron antes de que se guardara; y la etapa que arrancó y no terminó, la que está en curso o donde falló el proyecto, con `started_at` de `metadata.stage_started_at`, `duration_s` en `null` y `finished_at` solo si el proyecto falló: `pipeline_error_at`) y `uploaded_by_detail` (sin el email). `eta_seconds` mientras se procesa (el estimado de Nuevo proyecto menos lo que tardaron las etapas terminadas, más la espera hasta el próximo intento si está reintentando). `retry` mientras reintenta después de un error transitorio (`{attempt, max_attempts, next_attempt_at}`: «Reintentando (2 de 4)…»), `null` si no. Falta `duration_seconds` (la duración sale de `metadata.source_media`). Cada clip trae `preview_url` y `thumbnail_url`, y el proyecto `thumbnail_url` (la miniatura de su primer clip que tenga una): son URLs temporales (1 h, se firman de nuevo en cada respuesta) y vienen en `null` cuando no hay render o no hay miniatura. `rerender` (`{ clip_ids, seconds }`) dice qué renderizaría ahora `rerender/`, con la regla de la vista: la web estima el costo con eso. `render_outdated` (y `style_outdated` en cada clip) avisa que un PATCH por la API cambió el estilo sin renderizar: los clips entregados todavía tienen el anterior. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Project |
| Errores | **404** No existe o es de otro workspace. La UI muestra K1. |
| Pantallas | D1, D1e, D1f, D3, D4, D5 |

#### `PATCH /api/v1/projects/:id/`

Renombra el proyecto o cambia su brand kit. Gratis: no renderiza ni reserva nada.

| | |
|---|---|
| Id | `projects.update` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.partial_update (ModelViewSet) + VideoProjectSerializer.update` |
| Nota | El PATCH acepta más campos del serializer, nunca el video (`source_file`, `video_url`); el frontend solo manda `title` o `brand_kit`, así que no debería ver ese 400 del video. Mientras el proyecto renderiza solo cambia el título: el brand kit espera como el resto del estilo (409 `{ detail }`), porque el render lo lee (su fuente, los colores de los subtítulos y el logo). Guardar un kit es gratis y no renderiza nada; si lo que el render aplica cambia, o con un PATCH por la API que cambia lo que lee el render (layout, subtítulos, encuadre), la respuesta trae `render_outdated: true` y cada clip entregado `style_outdated: true` hasta que se rendericen. Los colores se guardan en mayúsculas (`#ff2d55` → `#FF2D55`). El cuerpo puede pesar hasta 5 MB (413 `request_too_large`), como cualquier pedido sin archivo. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | UpdateProjectRequest |
| Respuesta 200 | Project |
| Errores | **400** Título vacío, o un `brand_kit` que no es de este workspace (400 en `brand_kit`, como al crear). O el pedido trae `source_file` o `video_url`: el video de un proyecto no se cambia (se cobró al crear), con cualquier tipo de proyecto. 400 en ese campo: «El video de un proyecto no se puede cambiar. Creá un proyecto nuevo.»<br>**403** El rol no puede editar (Lector).<br>**409** El proyecto se está renderizando y el pedido cambia algo que el render lee, más que `title` y `brand_kit` (ProjectRenderingError, `CHANGES_WHILE_RENDERING`). El cuerpo trae solo `{ detail }`; el código `project_rendering` no llega. Renombrar y cambiar el brand kit siempre se puede. |
| Pantallas | B2, D1, D5 |

#### `DELETE /api/v1/projects/:id/`

Borra el proyecto con su video, sus clips y sus publicaciones programadas. No devuelve lo cobrado.

| | |
|---|---|
| Id | `projects.delete` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.destroy + views_clips.project_delete_decision` |
| Nota | Nada liquida una reserva cuyo proyecto ya no existe, por eso el 409. No devuelve nada de lo cobrado. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no puede borrar (Lector; Editor solo los propios).<br>**409** `{ error, code }`: el proyecto puede estar procesando o renderizando (`project_processing`), terminó con tokens reservados sin liquidar (`reservation_open`), o una publicación de uno de sus clips se está subiendo (`post_processing`, como en `clips.delete`: borrarlo ahí dejaría en la red un post que OneCreator ya no conoce). El diálogo muestra el mensaje del servidor. Uno trabado del todo (ningún worker y nada en `RENDER_STUCK_AFTER_SECONDS`, sin nada entregado) se borra y devuelve lo reservado. |
| Pantallas | B2, D1, D4 (diálogo) |

#### `GET /api/v1/projects/:id/paper-edit-data/`

Datos de la revisión: video proxy, transcripción, clips sugeridos y metadata.

| | |
|---|---|
| Id | `projects.paperEditData` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.paper_edit_data` |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | PaperEditData |
| Errores | **404** No existe o es de otro workspace. |
| Pantallas | D2 |

#### `POST /api/v1/projects/:id/approve-paper-edit/`

Aprueba los segmentos elegidos, reserva el costo del render y lo despacha.

| | |
|---|---|
| Id | `projects.approvePaperEdit` |
| Backend | ✅ existe · `back/apps/videos/views.py · VideoProjectViewSet.approve_paper_edit` |
| Nota | Propuesto: 409 con `code: "not_awaiting_approval"` para un proyecto que ya no está en revisión y 403 con `code` para el límite del plan, en lugar de los 400 de hoy. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | ApprovePaperEditRequest |
| Respuesta 200 | ApprovePaperEditResponse |
| Errores | **400** Tres casos, todos `{ error }` (se distinguen con `approveErrorKind()` de `src/lib/error-messages.ts`): el proyecto ya no está en revisión ("El proyecto no está en espera de aprobación. Estado actual: rendering"): la UI avisa y lleva a Clips; el plan no permite la duración o la resolución ("Error en el motor de precios: …"): la UI abre D3; segmentos inválidos. De estos últimos, uno más largo que el límite del render (PR #124: "…cada segmento puede durar hasta 1800 segundos. Dividí los más largos en varios.") se muestra con la frase del servidor; el resto, con un mensaje genérico.<br>**402** Saldo insuficiente: `{ error, required }`. La UI abre D2.<br>**409** Solo en la carrera de dos aprobaciones simultáneas: `{ error }`. La UI lleva a Clips. |
| Pantallas | D2 |

#### `POST /api/v1/projects/:id/redispatch/`

Vuelve a despachar el pipeline de un proyecto que falló, desde la última etapa terminada. Si lo que falta se había devuelto, lo reserva de nuevo por el mismo monto.

| | |
|---|---|
| Id | `projects.redispatch` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ProjectRedispatchView` |
| Nota | No cobra lo que sigue pagado: un proyecto con los clips elegidos sigue gratis (su render se paga solo). Lo que se devolvió al fallar (una etapa antes de elegir los clips, o el render de un video completo) se reserva otra vez y el pipeline lo liquida como al crear. Responde `cost_details` cuando reservó. El proyecto sigue `failed` hasta que la tarea lo reabre. Uno que falló con `IngestionStuck` (su ingesta no avanzaba y se devolvió la reserva) también reserva de nuevo y corre. Solo el mensaje de este pedido lo reabre: una copia vieja que llega tarde no corre nada. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 202 | RedispatchResponse |
| Errores | **402** Saldo insuficiente para volver a reservar lo devuelto: `{ error, required }`. La UI abre D2.<br>**403** Solo Dueño y Admin.<br>**409** `{ error, code }`: no está en error (`not_failed`), la moderación frenó su contenido (`moderation_blocked`, solo `UnsafeContentError`), su ingesta nunca se encoló al crearlo (`not_queued`: se crea de nuevo), sus clips ya se liquidaron y se reintentan de a uno desde Clips (`render_settled`), su video completo ya se renderizó (`use_rerender`), no tiene reserva de creación (`no_reservation`) o su link dura más de las 3 h que procesa la app (`duration_app`: falló con `LinkTooLongForAppError`; se crea otro con un video más corto). Uno que falló con `LinkTooLongError` sí se re-despacha: el plan pudo cambiar.<br>**503** No se pudo encolar: lo reservado vuelve (el proyecto queda con `pipeline_error_code: "RedispatchNotQueued"`) y se puede probar de nuevo. |
| Pantallas | D1 |

#### `POST /api/v1/projects/:id/rerender/`

Renderiza todos los clips de nuevo con otro estilo (layout, subtítulos). Cobra el render.

| | |
|---|---|
| Id | `projects.rerender` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ProjectRerenderView` |
| Nota | Un video completo es su único clip; en un proyecto de clips, los que se entregaron o fallaron y los `draft` que un render pagó y nunca entregó (nunca un sugerido de la revisión). Reserva `render_cost` de la suma de sus segundos y guarda el estilo en la misma transacción. `render_resolution` no cambia (se cobró al crear). Se cobra lo entregado (CLIP_RENDER). `brand_kit` junto con otro cambio se guarda con el estilo y no cambia el costo: el precio sale de los segundos y la resolución. La web no lo manda: el brand kit se cambia aparte, gratis. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | RerenderRequest |
| Respuesta 202 | PaidActionResponse |
| Errores | **400** Un campo del estilo inválido (por campo, como el PATCH del proyecto), o un clip más largo de lo que un render termina.<br>**400** `{ error, code: "brand_kit_not_rendered" }`: el pedido trae `brand_kit` y nada de lo que el render lee cambia: ni el estilo, ni lo que el render aplica del kit (su fuente, los dos colores de los subtítulos y el logo). Saldría el mismo video: no se reserva nada y no se guarda; se cambia gratis con `PATCH projects/:id/`. Un kit con otra fuente, otros colores u otro logo sí es un cambio de estilo: 202 y se cobra como cualquier otro.<br>**402** Saldo insuficiente: `{ error, required }`. La UI abre D2.<br>**403** El plan no permite la resolución o la suma de segundos (`code: "resolution"` / `"duration"`). La UI abre D3.<br>**409** `{ error, code }`: el proyecto está procesando o renderizando (`project_processing`, `project_rendering`, `clip_rendering`), espera la revisión (`awaiting_approval`), tiene un render sin liquidar (`render_unsettled`), un clip con publicaciones pendientes (`posts_pending`) o no tiene clips (`no_clips`). |
| Pantallas | D1, D4, D5 |

#### `POST /api/v1/projects/:id/render/stop/`

Detiene el render en curso: los clips que todavía están en cola no se renderizan ni se cobran; los que ya se están renderizando terminan y se cobran.

| | |
|---|---|
| Id | `projects.stopRender` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ProjectRenderStopView` |
| Nota | Los clips en cola (`draft` con `render_queued`) pasan a `failed`, el estado que ningún worker toma: su mensaje, si sigue en la cola, no renderiza nada. Los que ya están `rendering` no se tocan. No hay un cobro ni una devolución nuevos: el render tiene una sola reserva, que se liquida una vez por los segundos entregados cuando no queda nada renderizando. Si no quedaba nada, se liquida en este pedido (`refunded`); si quedan clips terminando, al terminar el último (`refund_pending` es un estimado: la parte de los segundos detenidos). Un clip que ya tenía archivo (un «renderizar de nuevo») vuelve a ese archivo; uno que nunca se renderizó queda `failed` y se renderiza después con «Reintentar» o «Renderizar todo de nuevo», pagando ese render. La actividad dice «Render detenido: N clips sin renderizar. Te devolvimos X tokens.» con quien lo detuvo (en un video completo, «Render detenido: quedó el video anterior. …»); la campana no avisa de un render detenido entero. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | StopRenderResponse |
| Errores | **403** El rol no puede renderizar (lector).<br>**409** `{ error, code: "not_rendering" }`: el proyecto no se está renderizando (ya terminó, o un segundo click después de detenerlo). La UI avisa y refresca.<br>**409** `{ error, code: "whole_video_first_render" }`: es el primer render de un video completo, que paga su reserva de creación junto con el procesamiento (todo o nada): no se detiene. La UI muestra el botón deshabilitado con ese motivo. Un video completo que se renderiza de nuevo sí se detiene. |
| Pantallas | D1, D3, D5 |

#### `GET /api/v1/projects/:id/activity/`

Quién hizo qué en el proyecto y sus movimientos de tokens, del más nuevo al más viejo.

| | |
|---|---|
| Id | `projects.activity` |
| Backend | ✅ existe · `back/apps/videos/views_project_data.py · ProjectActivityView + services/project_activity.py · build_activity` |
| Nota | No hay un registro de eventos: se arma con lo guardado. Creación (`created_at`, `uploaded_by`), prompt (`metadata.pte` y la hora de su AIUsageRecord), revisión (AIUsageRecord de la selección; dice los clips que se sugirieron, `ai_rationale_log.suggestions_count`, no los que quedaron después de aprobar), aprobación (su reserva y quién la hizo), reservas, cobros y devoluciones (todas las Transaction del proyecto: las que tienen `project` y, sin proyecto, las que nombra su metadata en las claves `*reservation_id` y en `replaced_reservation_ids`, siempre de la billetera de su workspace y nunca las de otro proyecto; con `settled_at` y `reserved_amount` desde la migración 0012 de payments; la reserva, su cobro y su devolución traen `reservation_state`, cómo terminó esa reserva: son ítems de un mismo movimiento del saldo, no cobros ni ingresos aparte; con todas las reservas, los montos con signo suman lo que el proyecto movió el saldo; el cobro se llama como su reserva, «Cobro por reintentar «Clip»», «Cobro por renderizar «Clip»», «Cobro por renderizar todo de nuevo», y «Cómo se calculó» muestra esa `description`), fin del render (un ítem por cada render que cerró, cuando se liquidó la reserva que lo pagó, con el id de esa reserva: el render del proyecto dice cuántos clips dejó, el de un solo clip lo nombra, «Terminó el render de «Clip»»; lo que dice sale de cómo terminó ese render, `metadata.render_outcomes`, así que el «Terminó el render» de la aprobación sigue ahí cuando un render posterior falla; si su reserva terminó devuelta entera, `description` no dice «Terminó el render» sino que no se pudo renderizar, lo que se devolvió y, cuando el backend restauró lo que había, «quedó el clip anterior»), falla (`pipeline_error_at`) y publicaciones (ScheduledPost, sin quién las programó: `actor` null). No aparecen porque no se guardan: `project_renamed`, `clip_edited` y `clip_retried`, ni una reserva de antes de la migración 0015 de payments que no quedó vinculada (el render automático ya liquidado de un proyecto que después se aprobó). Lo ven todos los roles. Máximo 200 ítems: entran primero los movimientos de tokens, cada reserva entera, y el resto se completa con los ítems más nuevos; los otros ítems guardan 20 lugares para los más nuevos (una falla, un post). |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | ActivityItem[] |
| Errores | **404** No existe o es de otro workspace. |
| Pantallas | D1f |

#### `POST /api/v1/projects/:id/clips/download/`

Arma un .zip con los clips listos (todos, o los de `clip_ids`) y devuelve la URL temporal.

| | |
|---|---|
| Id | `projects.downloadAll` |
| Backend | ✅ existe · `back/apps/videos/views_project_data.py · ProjectClipsDownloadView + services/clip_download.py · build_project_zip` |
| Nota | Se arma mientras espera el pedido: lee los tamaños antes de bajar nada, copia cada clip del almacenamiento al .zip por partes (sin comprimir: son MP4), lo guarda en `exports/zips/` y devuelve la URL firmada por 1 h, con `Content-Disposition: attachment`. Borra siempre la carpeta temporal, y cada pedido borra los .zip vencidos. Entran los clips `completed` y `published` con archivo; los ids de `clip_ids` que no son de clips listos del proyecto (de otro proyecto o workspace) se ignoran. Lo puede pedir cualquier rol (`clip.download`). |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | { clip_ids?: Id[] } |
| Respuesta 200 | { url: string, expires_at: IsoDateTime } |
| Errores | **400** `clip_ids` no es una lista de ids, o trae más de 50.<br>**404** No existe o es de otro workspace.<br>**409** Ningún clip está listo todavía.<br>**422** Supera el tope del .zip: `code: "zip_too_large"` (`limit` en bytes, 1 GB por defecto) o `code: "zip_too_many_clips"` (`limit` en clips, 50). La UI muestra el mensaje del servidor: elegir menos o bajarlos de a uno.<br>**429** Ya se está armando otro .zip en el mismo workspace (un lock de Redis con dueño, entre todos los workers).<br>**503** Error del almacenamiento (`code: "storage_unavailable"`) o el armado, subida incluida, pasó el tiempo máximo (`code: "zip_timeout"`, 140 s por defecto). |
| Pantallas | D3 |

### Clips

Contrato: `src/api/contracts/clips.ts` · Hooks: `src/api/hooks/clips.ts` · Mocks: `src/api/mocks/handlers/clips.ts`

#### `GET /api/v1/clips/:id/`

Un clip con sus datos, sus capas y dónde está publicado.

| | |
|---|---|
| Id | `clips.detail` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ClipDetailView.get + VideoClipSerializer` |
| Nota | Los mismos campos que el clip dentro del proyecto, con `preview_url` (reproduce el render; `null` si el clip no está `completed` o `published`) y `thumbnail_url` (`null` si no hay miniatura): URLs temporales de 1 h. `posts` trae cada publicación del clip, en cualquier estado (también borradores y fallidas), con `id`, `platform`, `status` y `publish_at`, ordenadas por `publish_at`: el clip dentro del proyecto, en la lista de proyectos y en `paper-edit-data` trae lo mismo, leído en una sola consulta para toda la respuesta. En el modo híbrido de la demo (clips reales, publicaciones en mocks) solo trae las publicaciones del backend: lo que se publica en la demo no las cambia. El extra propuesto `error_code` todavía no llega. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Clip |
| Errores | **404** No existe o es de otro workspace. |
| Pantallas | D4, E1 |

#### `PATCH /api/v1/clips/:id/`

Cambia el título o el recorte. No renderiza: para eso está `render`.

| | |
|---|---|
| Id | `clips.update` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ClipDetailView.patch` |
| Nota | El 409 sigue la regla que ya aplica `VideoProjectSerializer.update` al PATCH del proyecto (ProjectRenderingError): lo que el render lee no cambia debajo de él. Un recorte nuevo borra las vistas previas del clip (muestran el anterior). |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | UpdateClipRequest |
| Respuesta 200 | Clip |
| Errores | **400** Por campo (`{ end_time: [...] }`): fin menor o igual al inicio, fuera del video, más largo de lo que un render termina (1800 s por defecto), título vacío o un número inválido.<br>**403** El rol no puede editar (Lector).<br>**409** El pedido cambia el recorte y el proyecto se está renderizando (o tiene un render del clip sin liquidar): `{ error, code: "project_rendering" }`; o el pipeline todavía procesa el proyecto: `code: "project_processing"`; o el clip tiene publicaciones programadas, en cola o subiéndose: `code: "posts_pending"` (salen con el archivo con que se confirmaron, y un recorte nuevo no se podría renderizar hasta que salgan). Solo `title` se puede cambiar mientras tanto. La UI avisa y deja el borrador como está. |
| Pantallas | D4, D3, D5 |

#### `DELETE /api/v1/clips/:id/`

Borra el clip y cancela sus publicaciones programadas.

| | |
|---|---|
| Id | `clips.delete` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ClipDetailView.delete` |
| Nota | Borra también sus capas y vistas previas, y sus archivos después del commit. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no puede borrar (Lector).<br>**409** El proyecto se está renderizando o procesando (`code: "project_rendering"`): un clip entregado que se borra a mitad del render dejaría corto el cobro. O una publicación del clip se está subiendo (`code: "post_processing"`). |
| Pantallas | D3 |

#### `POST /api/v1/clips/:id/render/`

Vuelve a renderizar el clip con su recorte actual y la configuración del proyecto. Cobra por la duración del clip.

| | |
|---|---|
| Id | `clips.render` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ClipRenderView` |
| Nota | Reserva `render_cost` de los segundos del clip y pone el proyecto en `rendering` hasta que el clip termina: mientras tanto no se renderiza otro clip del mismo proyecto (409 `project_rendering`). Se cobra lo entregado; si el render falla, se devuelve y un clip que ya estaba entregado vuelve a `completed` (o `published`) con su archivo de antes (CLIP_RENDER, documents/ia/06). |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 202 | PaidActionResponse |
| Errores | **400** El clip dura más de lo que un render termina (1800 s por defecto): `{ error }`.<br>**402** Saldo insuficiente: `{ error, required }`. La UI abre D2.<br>**403** El plan actual no permite la resolución del proyecto (`code: "resolution"`) o la duración del clip (`code: "duration"`, con `limit` en segundos). La UI abre D3.<br>**409** `{ error, code }`: el clip ya se está renderizando (`clip_rendering`), o su proyecto (`project_rendering`), o el pipeline lo procesa (`project_processing`), o espera la revisión (`awaiting_approval`: se renderiza al aprobarla), o el render anterior no se liquidó todavía (`render_unsettled`), o el clip tiene publicaciones programadas, en cola o subiéndose (`posts_pending`: el render nuevo reemplaza su archivo). |
| Pantallas | D4, D5 |

#### `POST /api/v1/clips/:id/retry/`

Reintenta el render de un clip que falló. Cobra su render: su parte se devolvió cuando falló, así que el clip se paga una vez en total.

| | |
|---|---|
| Id | `clips.retry` |
| Backend | ✅ existe · `back/apps/videos/views_clips.py · ClipRetryView` |
| Nota | El cuerpo es el clip (en `draft` con `render_queued: true` hasta que su render empieza) más `final_cost` y `transaction_id`. Un segundo click mientras el clip espera o se renderiza recibe 409 `clip_rendering`, no `not_failed`. No hay reintento gratis: el reparto por segundos entregados ya devolvió lo que el clip fallido no entregó, y el modelo no guarda por qué falló. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 202 | RetryClipResponse |
| Errores | **402** Saldo insuficiente: `{ error, required }`. La UI abre D2.<br>**403** El plan no permite la resolución o la duración (`code`), como `render`. La UI abre D3.<br>**409** El clip no está en error (`code: "not_failed"`), o su proyecto se está renderizando o procesando (los mismos códigos que `render`). |
| Pantallas | D3 |

#### `GET /api/v1/clips/:id/download/`

Link de descarga firmado y temporal del clip renderizado.

| | |
|---|---|
| Id | `clips.download` |
| Backend | ✅ existe · `back/apps/videos/views_project_data.py · ClipDownloadView + services/clip_download.py · clip_download` |
| Nota | En R2 la URL firmada (1 h) pide `Content-Disposition: attachment` con `filename`, así el navegador guarda el archivo aunque sea de otro origen. En local (USE_R2=False) es la URL absoluta de /media/. `filename` es el título en minúsculas, con guiones en lugar de lo que no es letra o número, y `.mp4` («clip.mp4» si queda vacío). Lo puede pedir cualquier rol (`clip.download`). |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | { url: string, filename: string, expires_at: IsoDateTime } |
| Errores | **404** No existe o es de otro workspace.<br>**409** El clip todavía no está renderizado.<br>**503** No se pudo firmar el link o el archivo no está en el almacenamiento (`code: "storage_unavailable"`). |
| Pantallas | D3, D4, D5 |

#### `POST /api/v1/clips/:clipId/preview/`

Pide una vista previa gratis en 360p, o devuelve la que ya está en curso. Nunca reserva tokens.

| | |
|---|---|
| Id | `clips.requestPreview` |
| Backend | ✅ existe · `back/apps/videos/views.py · ClipPreviewView.post` |
| Nota | Responde 202 si la encola y 200 si ya había una en curso. El mapa (D4) todavía la da por faltante. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 202 | ClipPreview |
| Errores | **409** El video fuente todavía no está, o el proyecto es de video completo (no tiene vista previa): `{ error }`.<br>**429** El workspace ya tiene el máximo de vistas previas en curso. La UI pide esperar unos segundos. |
| Pantallas | D2, D4 |

#### `GET /api/v1/clips/:clipId/preview/`

La vista previa vigente más nueva del clip. Se consulta cada 5 s hasta `ready` o `failed`.

| | |
|---|---|
| Id | `clips.preview` |
| Backend | ✅ existe · `back/apps/videos/views.py · ClipPreviewView.get` |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | ClipPreview |
| Errores | **404** No hay vista previa vigente: `{ error }`. No es un error para la UI: ofrece pedir una. |
| Pantallas | D2, D4 |

### Brand kits

Contrato: `src/api/contracts/brandkits.ts` · Hooks: `src/api/hooks/brandkits.ts` · Mocks: `src/api/mocks/handlers/brandkits.ts`

#### `GET /api/v1/brand-kits/`

Brand kits del workspace.

| | |
|---|---|
| Id | `brandKits.list` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.list + BrandKitSerializer` |
| Nota | Desde el PR #125 la vista lee `X-Workspace-Id` y devuelve solo los kits del workspace activo (404 si el usuario no es miembro activo de ese workspace). La UI igual compara `workspace` antes de tocar el default de otro kit: es una defensa que no cuesta nada. Propuesto, todavía no existe: `watermark_position` (esquina de la marca de agua, F2). Mientras la respuesta no lo traiga, la UI no muestra el selector de esquina y el logo va abajo a la derecha. El render aplica la fuente principal, los colores de texto y de fondo y el logo del kit del proyecto; guardarlo en un proyecto es gratis (`projects.update`) y cada pantalla que lo elige o lo muestra dice qué aplica (`lib/brand-kit.ts`). `font_unusable` y `logo_unusable` dicen que el archivo guardado no se puede dibujar: la pantalla pide subirlo de nuevo. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | BrandKit[] |
| Pantallas | F1, C1, B2, D5 |

#### `POST /api/v1/brand-kits/`

Crea un brand kit (multipart por las fuentes, el logo y los videos).

| | |
|---|---|
| Id | `brandKits.create` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.create/perform_create` |
| Nota | Desde el PR #125 lo crea en el workspace de `X-Workspace-Id`, y aplica el rol: el Lector recibe 403 `{ detail }` en español. Sin ningún workspace responde 400. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido (multipart) | BrandKitInput |
| Respuesta 201 | BrandKit |
| Errores | **400** Validación por campo (nombre vacío, color que no es `#RRGGBB`, fuente que no se puede leer, logo que no es una imagen o de más de 4096 px de lado o 16 MP, archivo más pesado que su tope).<br>**413** El pedido pesa más que los archivos del kit juntos (112 MB) más 1 MB: `{ error, code: "file_too_large", limit_bytes }`, sin leer el cuerpo. Cada archivo tiene su tope (fuentes 5 MB, logo 2 MB, intro y outro 50 MB): pasado de ese, es un 400 en su campo con el texto de la web. La web revisa los dos antes de subir.<br>**403** El rol no puede crear ni editar brand kits (Lector). |
| Pantallas | F1, F2 |

#### `GET /api/v1/brand-kits/:id/`

Un brand kit.

| | |
|---|---|
| Id | `brandKits.detail` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.retrieve` |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | BrandKit |
| Errores | **404** No existe o es de otro workspace. |
| Pantallas | F2 |

#### `PATCH /api/v1/brand-kits/:id/`

Edita un brand kit. Con `is_default: true` pasa a ser el default del workspace.

| | |
|---|---|
| Id | `brandKits.update` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.perform_update/_save_one_default + brand_kit_service` |
| Nota | Un solo default por workspace, garantizado en el backend. `is_default: true` desmarca el default anterior en la misma transacción, con la fila del workspace bloqueada: dos pedidos a la vez terminan con uno solo (gana el último). Crear un kit con `is_default: true` hace lo mismo. Además hay una restricción única parcial en la base (`one_default_brand_kit_per_workspace`). `is_default: false` sobre el kit default se acepta y deja al workspace sin default, igual que borrarlo: ningún otro kit se promueve solo y los proyectos nuevos salen sin kit preseleccionado. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido (multipart) | { name?: string, description?: string, primary_color?: HexColor, secondary_color?: HexColor, accent_color?: HexColor, primary_font?: unknown \\| "", secondary_font?: unknown \\| "", watermark_logo?: unknown \\| "", intro_video?: unknown \\| "", outro_video?: unknown \\| "", is_default?: boolean, watermark_position?: WatermarkPosition } |
| Respuesta 200 | BrandKit |
| Errores | **400** Validación por campo, como al crear.<br>**413** El pedido pesa más que los archivos del kit juntos (112 MB) más 1 MB: `{ error, code: "file_too_large", limit_bytes }`, sin leer el cuerpo. Cada archivo tiene su tope (fuentes 5 MB, logo 2 MB, intro y outro 50 MB): pasado de ese, es un 400 en su campo con el texto de la web. La web revisa los dos antes de subir.<br>**403** El rol no puede crear ni editar brand kits (Lector).<br>**404** No existe o es de otro workspace.<br>**409** `{ detail, error, code: "brand_kit_rendering" }`: un proyecto que usa el kit se está renderizando y el pedido cambia algo que el render dibuja (fuente principal, color de texto o de fondo, logo) o lo borra. El nombre, la descripción, el acento, la intro, el outro y el default cambian igual. |
| Pantallas | F1, F2 |

#### `DELETE /api/v1/brand-kits/:id/`

Borra un brand kit. Los proyectos que lo usaban quedan sin kit (SET_NULL).

| | |
|---|---|
| Id | `brandKits.delete` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.destroy` |
| Nota | Borrar el kit default deja al workspace sin default: ningún otro kit se promueve solo. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no puede crear ni editar brand kits (Lector).<br>**409** `{ detail, error, code: "brand_kit_rendering" }`: un proyecto que usa el kit se está renderizando y el pedido cambia algo que el render dibuja (fuente principal, color de texto o de fondo, logo) o lo borra. El nombre, la descripción, el acento, la intro, el outro y el default cambian igual. |
| Pantallas | F1, F2 |

#### `POST /api/v1/brand-kits/:id/duplicate/`

Copia un brand kit con sus archivos ("Copia de …", "Copia 2 de …"). La copia nunca es default.

| | |
|---|---|
| Id | `brandKits.duplicate` |
| Backend | ✅ existe · `back/apps/videos/views.py · BrandKitViewSet.duplicate + back/apps/videos/services/brand_kit_service.py · duplicate_brand_kit` |
| Nota | Sin cuerpo. La copia queda en el workspace activo, a nombre de quien la pide, como «Copia de {nombre}»; si el workspace ya tiene ese nombre, «Copia 2 de {nombre}», «Copia 3 de {nombre}»… (cortado a 100 caracteres). Copia todos los campos y cada archivo (fuentes, logo, intro, outro) a la carpeta del kit nuevo con el mismo nombre de archivo (`assets/logos/{id del kit}/logo.png`): los dos kits no comparten archivos. Nunca es default. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 201 | BrandKit |
| Errores | **403** El rol no puede crear ni editar brand kits (Lector).<br>**404** No existe o es de otro workspace.<br>**502** No se pudo copiar un archivo del kit (`code: "brand_kit_copy_failed"`). No se crea nada: ni el kit ni archivos sueltos. No es 503: el 503 queda para el mantenimiento (K5). |
| Pantallas | F1 |

### Redes sociales y publicaciones

Contrato: `src/api/contracts/social.ts` · Hooks: `src/api/hooks/social.ts` · Mocks: `src/api/mocks/handlers/social.ts`

#### `GET /api/v1/social-accounts/`

Una entrada por red (TikTok, Instagram Reels, YouTube Shorts) con su estado y sus límites.

| | |
|---|---|
| Id | `social.accounts` |
| Backend | ✅ existe · `back/apps/videos/views_social_accounts.py · SocialAccountListView + apps/integrations/social/accounts.py · accounts` |
| Nota | Cualquier miembro del espacio activo (`X-Workspace-Id`). Siempre las tres redes, en ese orden. Sin perfil en el proveedor, las tres `disconnected` sin preguntarle. Con perfil, el estado y el nombre son los del proveedor, leídos a lo sumo cada 15 s (conectar y desconectar borran esa copia): `expired` es una cuenta que la red pide autorizar de nuevo. `username` y `connected_at` son `null` si está desconectada. `limits` son las reglas del backend: `caption_max_chars` el mismo límite con el que valida el texto (TikTok e Instagram 2200, YouTube 5000), `hashtags_max` 30, 30 y 15, `max_duration_seconds` 600, 900 y 180, `aspect_ratios` los formatos del clip que la red acepta, con el recomendado primero: TikTok e Instagram `["9:16", "1:1", "16:9"]`, YouTube Shorts `["9:16", "1:1"]` (un video horizontal no es un Short). `tiktok`: el proveedor no da las opciones del creador, así que va un valor seguro para toda cuenta (`PUBLIC_TO_EVERYONE`, `MUTUAL_FOLLOW_FRIENDS` y `SELF_ONLY`; nada apagado) mientras TikTok no esté desconectada. Si el entorno limita la privacidad de TikTok (`SOCIAL_TIKTOK_PRIVACY_LEVELS`, por ejemplo solo `SELF_ONLY` en la demo que publica de verdad), `privacy_options` trae solo los niveles permitidos (puede venir vacío) y crear, editar o reintentar con otro es 400 bajo `tiktok`. Cada lectura queda guardada en el perfil: con ella el backend decide `account_not_connected` al publicar y el paso de onboarding `has_social_account`. Una sola lectura por espacio a la vez (los demás pedidos reciben la última conocida), con un tiempo corto para el proveedor; si falla, no se le vuelve a preguntar por 15 s y mientras tanto va la última lectura, o el 502 si no hay ninguna. Una red desconectada hace menos de 60 s sigue `disconnected` aunque el proveedor todavía la liste. Si el proveedor ya no conoce el perfil, las tres quedan `disconnected` (sin borrar el perfil: eso lo hace conectar de nuevo). |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | SocialAccount[] |
| Errores | **502** El proveedor de publicación no respondió o rechazó el pedido: `{error, code}` (`code` es el de la falla, por ejemplo `provider_unavailable`). No cambió nada. No es 503: el 503 queda para el mantenimiento de OneCreator (K5). |
| Pantallas | H3, E1, B2 |

#### `POST /api/v1/social-accounts/connect/`

Devuelve la URL de la red (vía Ayrshare) para autorizar la cuenta en una ventana aparte.

| | |
|---|---|
| Id | `social.connect` |
| Backend | ✅ existe · `back/apps/videos/views_social_accounts.py · SocialAccountConnectView + apps/integrations/social/accounts.py · connect_url` |
| Nota | La primera vez crea el perfil del espacio en el proveedor (Ayrshare), uno solo aunque lleguen dos pedidos a la vez. La URL abre la página del proveedor solo para esa red, en castellano, y vale 5 minutos: se pide al tocar «Continuar» y se abre con `window.open`. Sin `return_url`, el botón «Close» del proveedor cierra esa ventana (así lo usa D6: la web ve que se cerró y vuelve a leer las cuentas). Con `return_url`, ese botón lleva la ventana ahí, y tiene que ser de la web (`FRONTEND_URL`) para que no sirva de redirección abierta. La clave del perfil nunca sale del backend. Conectar es de los planes pagos (`allow_social_accounts`, que el plan público también trae): Gratis no conecta, ni reconecta. Si un espacio baja a Gratis, lo que ya estaba conectado queda y sigue publicando, y se puede desconectar; lo que no puede es conectar o reconectar. Hace falta además el email verificado, y que quede lugar: hay un tope de perfiles para todo OneCreator (`SOCIAL_MAX_PROFILES`, 10), y un perfil que nunca conectó una red se borra a los 7 días (`SOCIAL_UNLINKED_PROFILE_DAYS`). Si el proveedor ya no conoce el perfil, se arma uno nuevo una vez y se sigue. |
| Sesión | JWT · `X-Workspace-Id` · se puede repetir (una respuesta perdida no deja nada para revisar) |
| Pedido | { platform: Platform, return_url?: string } |
| Respuesta 200 | { connect_url: string } |
| Errores | **400** Por campo: `platform` que no es una de las tres redes, o `return_url` que no es de la web de OneCreator (`FRONTEND_URL`): `{campo: [mensaje]}`.<br>**403** El plan del espacio no incluye conectar redes (`code: "social_accounts"`; Gratis no) o el email del usuario no está verificado (`code: "email_not_verified"`): `{error, code}`, con el mensaje para mostrar. O el rol no conecta redes (solo Dueño y Admin): `{detail}`.<br>**404** El espacio se borró mientras se preparaba la conexión: `{error}`.<br>**409** No queda lugar para más perfiles en el proveedor (`code: "social_profiles_limit"`, el tope `SOCIAL_MAX_PROFILES` de todo OneCreator) o el perfil del espacio quedó a medio crear en el proveedor (`code: "profile_title_taken"`): `{error, code}`, con el mensaje para mostrar. Los resuelve soporte (runbook).<br>**429** Demasiados pedidos del usuario (30 por hora): `detail` dice cuánto esperar.<br>**502** El proveedor de publicación no respondió o rechazó el pedido: `{error, code}` (`code` es el de la falla, por ejemplo `provider_unavailable`). No cambió nada. No es 503: el 503 queda para el mantenimiento de OneCreator (K5). |
| Pantallas | D6, H3, E1 |

#### `DELETE /api/v1/social-accounts/:platform/`

Desconecta la cuenta de una red. Las publicaciones programadas o en cola en esa red quedan en error.

| | |
|---|---|
| Id | `social.disconnect` |
| Backend | ✅ existe · `back/apps/videos/views_social_accounts.py · SocialAccountDetailView + services/scheduled_posts.py · fail_network_posts` |
| Nota | Desvincula la red en el proveedor (no es error si ya no estaba). Después, las publicaciones de esa red en `SCHEDULED` o `QUEUED` pasan a `FAILED` con `error_code: "account_not_connected"`: se reconecta y se reintentan. Los borradores no cambian (al mandarlos se vuelve a mirar la cuenta), y una que se está publicando sigue su curso. Si el proveedor falla, es 502 y no cambia nada. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no desconecta redes (solo Dueño y Admin).<br>**404** `:platform` no es `TIKTOK`, `INSTAGRAM_REELS` ni `YOUTUBE_SHORTS`.<br>**502** El proveedor de publicación no respondió o rechazó el pedido: `{error, code}` (`code` es el de la falla, por ejemplo `provider_unavailable`). No cambió nada. No es 503: el 503 queda para el mantenimiento de OneCreator (K5). |
| Pantallas | H3 |

#### `GET /api/v1/scheduled-posts/`

Publicaciones del workspace, ordenadas por `publish_at`, con filtros por estado, red, rango y clip.

| | |
|---|---|
| Id | `social.posts` |
| Backend | ⚠️ existe en parte · hueco 8 · `back/apps/videos/views_social.py · ScheduledPostViewSet.list + ScheduledPostSerializer` |
| Nota | Lectura lista: paginada (25, máximo 100), orden por `publish_at`, filtros `status`, `platform`, `from`, `to`, `project` y `clip`, y `status_counts` (cuenta todos los estados con los demás filtros). Solo trae los posts del workspace activo (`X-Workspace-Id`; 404 si el post es de otro). `caption`, `hashtags`, `seo_status`, `error_code` y `error_message` se derivan de lo que ya guarda el modelo. Si al publicar el clip supera el límite de la red, queda `FAILED` sin enviar al proveedor, con `error_code: "clip_too_long"`: hay que acortar el clip y reintentar. `clip.thumbnail_url` es la miniatura del clip (URL temporal de 1 h; `null` si no tiene). `post_url` lo guarda el publicador al publicar; en TikTok queda `null`, porque TikTok procesa el video después de aceptarlo (el link llega más tarde: el backend se lo pide al proveedor cada pocos minutos, hasta 48 horas después de publicar, y lo completa en la misma publicación `PUBLISHED`; un video de TikTok publicado como privado, `tiktok.privacy_level: "SELF_ONLY"`, no tiene link hasta que su autor lo hace público en TikTok). `tiktok` son las opciones con que se creó la publicación de TikTok (`null` en las otras redes): `tiktok.privacy_level` dice quién la ve. Una publicación «ahora» queda `SCHEDULED` con `publish_at` en el pasado hasta que el despachador la toma (enseguida después del pedido; si no, el beat, hasta 5 min): la UI la consulta como si estuviera en cola. |
| Sesión | JWT · `X-Workspace-Id` |
| Query | PostsQuery |
| Respuesta 200 | { count: number, next: string \\| null, previous: string \\| null, results: ScheduledPost[], status_counts?: { [clave]: number } } |
| Pantallas | E2, D3, D4 (diálogo) |

#### `POST /api/v1/scheduled-posts/`

Publica ahora o programa un clip en una red. Con `draft: true` crea un borrador, que dispara la generación del texto con IA.

| | |
|---|---|
| Id | `social.createPost` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.create + services/scheduled_posts.py · create_posts` |
| Nota | Crear solo guarda: un borrador queda `DRAFT` y lo demás `SCHEDULED` (ahora, o la fecha pedida), y la publicación en la red la hace el worker después de que el despachador la encola. La respuesta de una publicación para ahora suele decir `SCHEDULED`, y puede decir `QUEUED` si el despachador ya la tomó. Ningún endpoint de publicaciones llama a la red: lo que tiene que salir queda `SCHEDULED` y lo encola `dispatch_scheduled_posts_batch`. Lo corre Celery Beat cada 5 min, y además una vez después de cada escritura que deja una publicación para ahora (crear, en lote, mandar un borrador, reintentar): así «ahora» sale enseguida, sin esperar al beat. Si el broker no toma ese pedido, la escritura responde igual y la encola el beat. Una publicación sin caption propio cuyo texto con IA está en camino (`seo_status: "pending"`) espera ese texto: queda `SCHEDULED` y sale apenas se guarda (o, si la generación falla, queda `FAILED` con el código del texto, salvo que tenga un texto anterior o propio, con el que sale). Un texto que nunca llega también es una falla: si el broker no tomó el pedido (`seo_dispatch_failed`) o el pedido pasó su ventana sin respuesta (la espera máxima de capacidad más 15 min: `seo_request_expired`), queda `seo_status: "failed"` y la publicación sin texto queda `FAILED`, nunca sale vacía. Cada escritura toma el lock de la fila del post y decide con el estado que lee bajo ese lock, igual que el despachador y el worker, así que nunca pisa una publicación que el despachador ya tomó; y dos corridas del despachador a la vez (dos pedidos, o un pedido y el beat) encolan cada publicación una sola vez. El clip tiene que ser del espacio activo y estar renderizado. Los límites del plan se miran en el servidor: programar pide `allow_scheduling`; sin `allow_crossposting` un clip sale en una sola red, contando sus publicaciones programadas, en cola, publicando o publicadas (no los borradores ni las fallidas). Sin plan no hay límites. La cuenta, red por red, con lo que dijo el proveedor la última vez que se leyó (`social.accounts`), sin llamarlo: desconectada es 409 `account_not_connected` («La cuenta de X no está conectada. Conectala para publicar.») y vencida también, con «está vencida. Reconectala para publicar.». Un perfil copiado de antes que nunca se leyó cuenta como conectado. Un borrador no la pide. Acepta `Idempotency-Key` (hasta 255 caracteres): el backend guarda por clave y workspace, durante 24 h, qué publicaciones creó; la misma clave devuelve esas publicaciones (tal como están ahora) sin crear nada, con otro cuerpo es 409, y una respuesta de error no se guarda. Al crear el post se pide el SEO (`seo_status: "pending"`). El texto con IA se pide solo si el proyecto tiene SEO y la publicación no trae caption y hashtags. Si otra publicación del mismo clip y la misma red ya tiene texto de la IA (o lo tenía un borrador descartado en las últimas 24 h), se reusa y llega `seo_status: "ready"`. Cada espacio pide hasta `AI_SEO_MAX_PER_WORKSPACE_PER_HOUR` (120) textos por hora, contando los que están en camino y las llamadas ya hechas: pasado eso la publicación se crea igual, con `seo_status: "failed"` (`error_log: "seo_rate_limited"`), y el usuario la escribe o la regenera más tarde. Una que sale (no un borrador) sin caption ni hashtags propios es entonces 400 `post_text_missing`, salvo `allow_empty_text: true`: saldría vacía. Con la confirmación la falla queda atrás (`seo_status: "none"`), así que reprogramarla después no vuelve a preguntar. Si la generación falla en un borrador, o en una publicación con caption propio, el estado no cambia y queda `seo_status: "failed"`. Lo que sale es lo que muestra la API: `caption` y `hashtags`, cada uno por su lado (los del usuario o, si no hay, los de la IA; uno que el usuario vació sobre el de la IA sale vacío), con las opciones de `tiktok`. Pendiente: los borradores que nadie manda no se borran solos. |
| Sesión | JWT · `X-Workspace-Id` · `Idempotency-Key` (una por envío; se repite al reintentar) |
| Pedido | CreatePostInput |
| Respuesta 201 | ScheduledPost |
| Errores | **400** Por campo (`{campo: [mensaje]}`): texto por encima del límite de la red (`caption`), demasiados hashtags o uno inválido (`hashtags`), clip de otro espacio o sin renderizar (`video_clip`), clip más largo de lo que acepta la red (`video_clip`), clip con un recorte guardado que todavía no se renderizó (`video_clip`, con `code: "clip_render_outdated"`), fecha pasada (`publish_at`) o falta `tiktok.privacy_level` (`tiktok`). En /bulk/ va además `index`, la posición de la publicación con el error, y `posts` si el lote está vacío, pasa de 60 o repite un clip en la misma red. O `{error, code: "post_text_missing"}` (con `index` en /bulk/): una publicación que sale sin texto propio cuando el espacio ya pidió sus textos con IA de la hora; se escribe el texto o se manda con `allow_empty_text: true`.<br>**403** El plan no permite programar (`code: "scheduling"`) o publicar el clip en varias redes (`code: "crossposting"`): `{error, code}`. O el rol no publica: `{detail}`.<br>**409** La cuenta de esa red no está conectada o está vencida (`code: "account_not_connected"`, el mensaje nombra la red): la UI pide conectar. O la `Idempotency-Key` ya se usó con otro cuerpo, o sus publicaciones ya no existen (`code: "idempotency_key_reused"`).<br>**429** El usuario creó demasiadas publicaciones en la última hora (300; un lote cuenta cada una): `detail` dice cuánto esperar. |
| Pantallas | E1 |

#### `POST /api/v1/scheduled-posts/bulk/`

Crea varias publicaciones juntas (varios clips, varias redes). Todo o nada.

| | |
|---|---|
| Id | `social.createPostsBulk` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.bulk + services/scheduled_posts.py · create_posts` |
| Nota | Hasta 60 publicaciones, en una sola transacción: un error en cualquiera (validación, plan, cuenta o de la base) no crea ninguna, y el 400 dice cuál con `index`. Un clip repetido en la misma red es 400. Las mismas reglas que `createPost`, y la misma `Idempotency-Key`: una clave repetida devuelve las publicaciones que creó el primer pedido. |
| Sesión | JWT · `X-Workspace-Id` · `Idempotency-Key` (una por envío; se repite al reintentar) |
| Pedido | { posts: CreatePostInput[] } |
| Respuesta 201 | { posts: ScheduledPost[] } |
| Errores | **400** Por campo (`{campo: [mensaje]}`): texto por encima del límite de la red (`caption`), demasiados hashtags o uno inválido (`hashtags`), clip de otro espacio o sin renderizar (`video_clip`), clip más largo de lo que acepta la red (`video_clip`), clip con un recorte guardado que todavía no se renderizó (`video_clip`, con `code: "clip_render_outdated"`), fecha pasada (`publish_at`) o falta `tiktok.privacy_level` (`tiktok`). En /bulk/ va además `index`, la posición de la publicación con el error, y `posts` si el lote está vacío, pasa de 60 o repite un clip en la misma red. O `{error, code: "post_text_missing"}` (con `index` en /bulk/): una publicación que sale sin texto propio cuando el espacio ya pidió sus textos con IA de la hora; se escribe el texto o se manda con `allow_empty_text: true`.<br>**403** El plan no permite programar (`code: "scheduling"`) o publicar el clip en varias redes (`code: "crossposting"`): `{error, code}`. O el rol no publica: `{detail}`.<br>**409** La cuenta de esa red no está conectada o está vencida (`code: "account_not_connected"`, el mensaje nombra la red): la UI pide conectar. O la `Idempotency-Key` ya se usó con otro cuerpo, o sus publicaciones ya no existen (`code: "idempotency_key_reused"`).<br>**429** El usuario creó demasiadas publicaciones en la última hora (300; un lote cuenta cada una): `detail` dice cuánto esperar. |
| Pantallas | E1c |

#### `GET /api/v1/scheduled-posts/:id/`

Detalle de una publicación. Se consulta cada 5 s mientras está en cola o publicando.

| | |
|---|---|
| Id | `social.post` |
| Backend | ⚠️ existe en parte · hueco 8 · `back/apps/videos/views_social.py · ScheduledPostViewSet.retrieve + ScheduledPostSerializer` |
| Nota | Lectura lista: paginada (25, máximo 100), orden por `publish_at`, filtros `status`, `platform`, `from`, `to`, `project` y `clip`, y `status_counts` (cuenta todos los estados con los demás filtros). Solo trae los posts del workspace activo (`X-Workspace-Id`; 404 si el post es de otro). `caption`, `hashtags`, `seo_status`, `error_code` y `error_message` se derivan de lo que ya guarda el modelo. Si al publicar el clip supera el límite de la red, queda `FAILED` sin enviar al proveedor, con `error_code: "clip_too_long"`: hay que acortar el clip y reintentar. `clip.thumbnail_url` es la miniatura del clip (URL temporal de 1 h; `null` si no tiene). `post_url` lo guarda el publicador al publicar; en TikTok queda `null`, porque TikTok procesa el video después de aceptarlo (el link llega más tarde: el backend se lo pide al proveedor cada pocos minutos, hasta 48 horas después de publicar, y lo completa en la misma publicación `PUBLISHED`; un video de TikTok publicado como privado, `tiktok.privacy_level: "SELF_ONLY"`, no tiene link hasta que su autor lo hace público en TikTok). `tiktok` son las opciones con que se creó la publicación de TikTok (`null` en las otras redes): `tiktok.privacy_level` dice quién la ve. Una publicación «ahora» queda `SCHEDULED` con `publish_at` en el pasado hasta que el despachador la toma (enseguida después del pedido; si no, el beat, hasta 5 min): la UI la consulta como si estuviera en cola. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | ScheduledPost |
| Errores | **404** No existe o es de otro workspace. |
| Pantallas | E2, E1 |

#### `PATCH /api/v1/scheduled-posts/:id/`

Edita el texto, reprograma, o publica un borrador (`publish_at`: fecha para programar, `null` para publicar ahora). Solo antes de `QUEUED`.

| | |
|---|---|
| Id | `social.updatePost` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.partial_update + services/scheduled_posts.py · update_post` |
| Nota | Solo `DRAFT` y `SCHEDULED`: un post `QUEUED` ya tiene su tarea en el broker con la hora vieja. `publish_at` con fecha programa o reprograma; `null` (o dentro de un minuto) lo deja `SCHEDULED` para ahora; sin el campo, un borrador sigue borrador. Al mandarlo se miran el clip, el plan, la cuenta y TikTok como al crear. Si su texto con IA falló y no tiene caption ni hashtags (ni propios ni de la IA), mandar el borrador o cambiarle el texto es 400 `post_text_missing` y no cambia nada, salvo que el pedido traiga `allow_empty_text: true`: así nunca sale vacío sin que nadie lo haya elegido (en YouTube el título sale igual, el del clip). Mover a otra hora una publicación ya programada (solo `publish_at`, el arrastre del calendario) no pregunta: sale con el texto con el que se aceptó. Un texto todavía en camino (un «Regenerar» después de la falla) no es una falla: la publicación lo espera. Al mandarlo se borra la falla del texto del borrador. Un `caption` o unos `hashtags` vacíos con `replaces_ai_text: true`, sobre una publicación que tiene el texto de la IA, lo quitan: sale sin esa parte, como lo muestra la respuesta (el ensayo 8 quitó los 7 hashtags y salieron igual). También mientras el texto con IA está en camino (`seo_status: "pending"`, todavía sin texto): el panel deja escribir mientras se genera, y una parte que la persona dejó vacía con `replaces_ai_text: true` queda vacía cuando el texto llega (un caption escrito antes de que llegara salía con los hashtags de la IA que la pantalla nunca mostró: revisión del PR #222). Sin `replaces_ai_text`, o sin texto con IA ni uno en camino, un vacío conserva lo que era: «el de la IA» si no se había quitado, así un formulario que se abrió mientras se generaba el texto no lo borra (la revisión del PR #214: mover solo la hora lo mandaba sin texto); quitado si ya se había quitado, así una pestaña con la web anterior, que manda las dos partes en cada edición, no lo trae de vuelta. E2 manda solo lo que la persona cambió. Un «Regenerar» que reemplaza el texto lo vuelve a traer, y un reintento de una publicación que la persona dejó sin texto sale así, sin preguntar. Guardar el texto mientras un «Regenerar» está en camino no lo cancela (sigue `pending` y sigue contando en el límite del espacio), pero el texto del usuario queda cuando llega el de la IA (`text_edited_at`). Ningún endpoint de publicaciones llama a la red: lo que tiene que salir queda `SCHEDULED` y lo encola `dispatch_scheduled_posts_batch`. Lo corre Celery Beat cada 5 min, y además una vez después de cada escritura que deja una publicación para ahora (crear, en lote, mandar un borrador, reintentar): así «ahora» sale enseguida, sin esperar al beat. Si el broker no toma ese pedido, la escritura responde igual y la encola el beat. Una publicación sin caption propio cuyo texto con IA está en camino (`seo_status: "pending"`) espera ese texto: queda `SCHEDULED` y sale apenas se guarda (o, si la generación falla, queda `FAILED` con el código del texto, salvo que tenga un texto anterior o propio, con el que sale). Un texto que nunca llega también es una falla: si el broker no tomó el pedido (`seo_dispatch_failed`) o el pedido pasó su ventana sin respuesta (la espera máxima de capacidad más 15 min: `seo_request_expired`), queda `seo_status: "failed"` y la publicación sin texto queda `FAILED`, nunca sale vacía. Cada escritura toma el lock de la fila del post y decide con el estado que lee bajo ese lock, igual que el despachador y el worker, así que nunca pisa una publicación que el despachador ya tomó; y dos corridas del despachador a la vez (dos pedidos, o un pedido y el beat) encolan cada publicación una sola vez. |
| Sesión | JWT · `X-Workspace-Id` |
| Pedido | UpdatePostRequest |
| Respuesta 200 | ScheduledPost |
| Errores | **400** Texto por encima del límite, fecha en el pasado, clip que se está renderizando de nuevo, clip más largo de lo que acepta la red o con un recorte guardado sin renderizar (`video_clip`; este con `code: "clip_render_outdated"`) al programar o mover la publicación, o falta `tiktok.privacy_level` al publicar un borrador de TikTok. O `{error, code: "post_text_missing"}`: falló el texto con IA (`seo_status: "failed"`) y la publicación, al mandar el borrador o al vaciarle el texto, saldría sin caption ni hashtags. El `error` sirve en cualquier pantalla («…escribilo o regeneralo.»); el panel E1 pregunta antes y manda `allow_empty_text: true`.<br>**403** El plan no permite programar (`code: "scheduling"`) o publicar el clip en otra red (`code: "crossposting"`), o el rol no publica.<br>**404** No existe o es de otro workspace.<br>**409** Ya está en cola o publicando (`code: "post_in_flight"`), ya salió (`post_published`) o falló (`post_failed`: se reintenta o se cancela). Al mandarla, sin cuenta: `account_not_connected`. |
| Pantallas | E2 |

#### `POST /api/v1/scheduled-posts/:id/cancel/`

Cancela una publicación que todavía no salió. La borra.

| | |
|---|---|
| Id | `social.cancelPost` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.cancel + services/scheduled_posts.py · cancel_post` |
| Nota | Borra `DRAFT`, `SCHEDULED`, `QUEUED` y `FAILED`, y también un `PROCESSING` trabado (la misma regla que `retryPost`): pudo haber salido, así que la UI avisa que cancelar no la borra de la red. La tarea de un post `QUEUED`, o el intento tardío de uno trabado, después no encuentra nada y termina sin publicar. Si el worker lo toma en el mismo momento, el pedido espera su lock y responde 409. Su texto con IA queda 24 h para el próximo borrador del mismo clip y la misma red. Ningún endpoint de publicaciones llama a la red: lo que tiene que salir queda `SCHEDULED` y lo encola `dispatch_scheduled_posts_batch`. Lo corre Celery Beat cada 5 min, y además una vez después de cada escritura que deja una publicación para ahora (crear, en lote, mandar un borrador, reintentar): así «ahora» sale enseguida, sin esperar al beat. Si el broker no toma ese pedido, la escritura responde igual y la encola el beat. Una publicación sin caption propio cuyo texto con IA está en camino (`seo_status: "pending"`) espera ese texto: queda `SCHEDULED` y sale apenas se guarda (o, si la generación falla, queda `FAILED` con el código del texto, salvo que tenga un texto anterior o propio, con el que sale). Un texto que nunca llega también es una falla: si el broker no tomó el pedido (`seo_dispatch_failed`) o el pedido pasó su ventana sin respuesta (la espera máxima de capacidad más 15 min: `seo_request_expired`), queda `seo_status: "failed"` y la publicación sin texto queda `FAILED`, nunca sale vacía. Cada escritura toma el lock de la fila del post y decide con el estado que lee bajo ese lock, igual que el despachador y el worker, así que nunca pisa una publicación que el despachador ya tomó; y dos corridas del despachador a la vez (dos pedidos, o un pedido y el beat) encolan cada publicación una sola vez. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **403** El rol no publica.<br>**404** No existe o es de otro workspace.<br>**409** Se está publicando (`code: "post_in_flight"`), ya se publicó (`post_published`) o no se pudo leer el lock del worker (`post_lock_unavailable`). |
| Pantallas | E2 |

#### `POST /api/v1/scheduled-posts/:id/retry/`

Reintenta una publicación que falló (también una trabada en `PROCESSING`).

| | |
|---|---|
| Id | `social.retryPost` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.retry + services/scheduled_posts.py · retry_post` |
| Nota | Un `FAILED`, o un `PROCESSING` trabado, vuelve a `SCHEDULED` para ahora (sin `error_log`) y lo encola el despachador enseguida. Trabado: su último intento empezó (`updated_at`) hace más de 15 min y el worker no tiene el lock del post; antes es 409, para no publicarlo dos veces mientras sale. Si el worker espera un reintento (`error_log` empieza con «Retry »), está en camino aunque no tenga el lock: recién cuenta como trabado pasado el `visibility_timeout` del broker (4 h) más la espera más larga del reintento (240 s). Un post trabado o que falló sin saber si salió (`error_code: "outcome_unknown"` o `"duplicate_content"`) puede estar publicado: la UI lo avisa antes de reintentar, porque reintentar lo manda con una clave de idempotencia nueva y el proveedor lo publica otra vez. Los reintentos automáticos del worker usan la misma clave mientras un intento anterior no tuvo respuesta clara, y si el pedido salió y se perdió la respuesta (conexión cortada, timeout de lectura, 504) no reintenta: queda `outcome_unknown`. Quedarse sin reintentos después de un intento así también es `outcome_unknown`, nunca `provider_unavailable`. Si lo que falló fue el texto con IA, vuelve a `DRAFT` con `seo_status: "failed"`: nunca salió y no se programa solo. Lo mismo una que saldría sin texto (ni propio ni de la IA) en un proyecto con SEO y sin un texto en camino: su texto nunca llegó, y reintentarla la mandaría vacía sin preguntar. Vuelve a `DRAFT` con `seo_status: "failed"` (`error_log: "seo_text_missing"`) y una clave de idempotencia nueva, y se manda como cualquier borrador (sin texto, con `allow_empty_text`). Ningún endpoint de publicaciones llama a la red: lo que tiene que salir queda `SCHEDULED` y lo encola `dispatch_scheduled_posts_batch`. Lo corre Celery Beat cada 5 min, y además una vez después de cada escritura que deja una publicación para ahora (crear, en lote, mandar un borrador, reintentar): así «ahora» sale enseguida, sin esperar al beat. Si el broker no toma ese pedido, la escritura responde igual y la encola el beat. Una publicación sin caption propio cuyo texto con IA está en camino (`seo_status: "pending"`) espera ese texto: queda `SCHEDULED` y sale apenas se guarda (o, si la generación falla, queda `FAILED` con el código del texto, salvo que tenga un texto anterior o propio, con el que sale). Un texto que nunca llega también es una falla: si el broker no tomó el pedido (`seo_dispatch_failed`) o el pedido pasó su ventana sin respuesta (la espera máxima de capacidad más 15 min: `seo_request_expired`), queda `seo_status: "failed"` y la publicación sin texto queda `FAILED`, nunca sale vacía. Cada escritura toma el lock de la fila del post y decide con el estado que lee bajo ese lock, igual que el despachador y el worker, así que nunca pisa una publicación que el despachador ya tomó; y dos corridas del despachador a la vez (dos pedidos, o un pedido y el beat) encolan cada publicación una sola vez. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | ScheduledPost |
| Errores | **400** El clip se está renderizando de nuevo, clip más largo de lo que acepta la red o con un recorte guardado sin renderizar (`video_clip`; este con `code: "clip_render_outdated"`), o es TikTok y le falta `tiktok.privacy_level`.<br>**403** El plan no permite el clip en otra red (`code: "crossposting"`), o el rol no publica.<br>**404** No existe o es de otro workspace.<br>**409** No está en error (`code: "post_not_failed"`: también el segundo reintento), se está publicando (`post_in_flight`), ya salió (`post_published`), no se pudo leer el lock del worker (`post_lock_unavailable`) o no hay cuenta (`account_not_connected`). |
| Pantallas | E2 |

#### `POST /api/v1/scheduled-posts/:id/regenerate-seo/`

Vuelve a generar el caption y los hashtags con IA. Responde con `seo_status: "pending"`; el texto anterior se conserva hasta que llega el nuevo.

| | |
|---|---|
| Id | `social.regeneratePostSeo` |
| Backend | ✅ existe · `back/apps/videos/views_social.py · ScheduledPostViewSet.regenerate_seo + services/scheduled_posts.py · regenerate_seo` |
| Nota | Encola `process_video_seo` con `regenerate`. Mientras tanto el post responde `seo_status: "pending"` con el texto anterior; cuando llega el nuevo reemplaza también el que escribió el usuario. Si la generación falla, el texto anterior queda y `seo_status` vuelve a `ready`. Una publicación `FAILED` al publicar (por ejemplo `outcome_unknown`) conserva ese error aunque falle el texto: es el aviso de que puede haber salido. Un pedido mientras otro está en camino no encola nada (el doble clic no paga dos veces). No gasta tokens de la billetera: el SEO se cobra una vez, al crear el proyecto; los límites por usuario (30 por hora) y por espacio (120 textos por hora, también los que piden las publicaciones nuevas) acotan lo que se gasta en el proveedor y en la capacidad que comparte la ingesta. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 202 | ScheduledPost |
| Errores | **403** El proyecto no pidió SEO o el plan no lo incluye (`code: "seo"`), o el rol no publica.<br>**404** No existe o es de otro workspace.<br>**409** Ya está en cola o publicando (`code: "post_in_flight"`) o ya se publicó (`post_published`): su texto no cambia.<br>**429** Demasiados pedidos del usuario (30 por hora): `detail` dice cuánto esperar. O el espacio ya pidió sus textos con IA de esta hora (`code: "seo_rate_limited"`, `{error, code}`). |
| Pantallas | E1, E2 |

### Notificaciones

Contrato: `src/api/contracts/notifications.ts` · Hooks: `src/api/hooks/notifications.ts` · Mocks: `src/api/mocks/handlers/notifications.ts`

#### `GET /api/v1/notifications/`

Las últimas 20 notificaciones del usuario en el workspace y cuántas están sin leer.

| | |
|---|---|
| Id | `notifications.list` |
| Backend | ✅ existe · `back/apps/notifications/views.py · NotificationListView + NotificationSerializer (apps/notifications/serializers.py)` |
| Nota | Solo las del usuario en el workspace activo, para cualquier rol, de la más nueva a la más vieja. `unread_count` cuenta todas las no leídas. Las escribe `apps/notifications/services.py` cuando el cambio hace commit: listo para revisar, render terminado (completo o parcial; un render que no entregó ningún clip y devolvió todo escribe «<proyecto>: no se pudo renderizar» con el texto de Actividad) y proyecto fallido (con lo devuelto) para el dueño y los miembros activos del workspace; el render de un solo clip (desde su editor o un reintento) no avisa si sale bien y, si se devolvió entero, escribe un `render_finished` «<proyecto>: no se pudo renderizar un clip» con el texto de Actividad para ese render; saldo bajo (`low_balance`: una reserva dejó el saldo disponible por debajo de `low_balance_threshold`; una sola vez hasta que el saldo vuelve al umbral) para el dueño y los admins; pago aprobado o rechazado (`payment_approved`, `payment_rejected`) para quien lo inició. Publicación fallida (`post_failed`): una publicación programada terminó `FAILED` (la red la rechazó, no se sabe si salió, se agotaron los reintentos, no había cuenta, o falló el texto con IA de una que iba a salir sin texto), para el dueño y los miembros activos, una vez por falla (si se reintenta y vuelve a fallar, avisa de nuevo); el título nombra el clip y la red («<clip>: no se pudo publicar en TikTok», o «<clip>: no sabemos si se publicó en TikTok» para `outcome_unknown` y `duplicate_content`), el cuerpo es el `error_message` de la publicación y `post_id` lleva a ella en Publicaciones (`/publicaciones?detalle=<id>`). Al desconectar una red, si fallan varias publicaciones se escribe una sola («Se desconectó TikTok: 3 publicaciones no van a salir», sin `post_id`). Si fallan muchas seguidas en el workspace, después de la tercera en 10 minutos se escribe una sola más («Fallaron varias publicaciones en pocos minutos», sin `post_id`) y el resto de esos 10 minutos no avisa. Cada una, menos las de pagos, manda además su email a quien tiene prendido ese tipo en `/me/notification-preferences/` (`apps/notifications/emails.py`). Los links de esos emails llevan el workspace en `?espacio=<id>`: `RequireSession` cambia a ese workspace antes de mostrar la página. Se guardan las últimas 20 por usuario y workspace. `project_id` y `post_id` quedan en null si el proyecto o la publicación se borran. Sin workspace, la lista vacía. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | NotificationsResponse |
| Errores | **404** El `X-Workspace-Id` no es un workspace del usuario. |
| Pantallas | J2, Barra |

#### `POST /api/v1/notifications/:id/read/`

Marca una notificación como leída.

| | |
|---|---|
| Id | `notifications.markRead` |
| Backend | ✅ existe · `back/apps/notifications/views.py · NotificationReadView` |
| Nota | Sin cuerpo. Solo la primera vez escribe `read_at`; repetirlo responde la misma notificación. Cualquier rol. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 200 | Notification |
| Errores | **404** No existe, es de otra persona o de otro workspace. |
| Pantallas | J2 |

#### `POST /api/v1/notifications/read-all/`

Marca todas como leídas.

| | |
|---|---|
| Id | `notifications.markAllRead` |
| Backend | ✅ existe · `back/apps/notifications/views.py · NotificationReadAllView` |
| Nota | Sin cuerpo. Solo toca las del usuario en el workspace activo que estaban sin leer. Cualquier rol. |
| Sesión | JWT · `X-Workspace-Id` |
| Respuesta 204 | NoContent |
| Errores | **404** El `X-Workspace-Id` no es un workspace del usuario. |
| Pantallas | J2 |

### Sistema

Contrato: `src/api/contracts/system.ts` · Hooks: `src/api/hooks/system.ts` · Mocks: `src/api/mocks/handlers/system.ts`

#### `GET /api/v1/status/`

Si la plataforma está en mantenimiento y hasta cuándo.

| | |
|---|---|
| Id | `system.status` |
| Backend | ✅ existe · `back/apps/core/views.py · SystemStatusView; apps/core/maintenance.py` |
| Nota | Se prende con MAINTENANCE_MODE y la ventana con MAINTENANCE_STARTS_AT / MAINTENANCE_ENDS_AT. Durante el mantenimiento este endpoint sigue en 200 y el resto de la API responde 503. |
| Sesión | Pública |
| Respuesta 200 | SystemStatus |
| Errores | **503** En mantenimiento sin poder responder: la UI muestra K5 igual. |
| Pantallas | K5 |

## Esquemas

### `common.ts`

**ColorValue:** string

**Decimal:** number \| string

**ErrorBody**

| Campo | Tipo |
|---|---|
| `error` (opcional) | string |
| `detail` (opcional) | string |
| `code` (opcional) | string |
| `required` (opcional) | Decimal |

**HexColor:** string

**Id:** string

**IsoDateTime:** string

**MemberRole:** "admin" \| "editor" \| "viewer"

**NoContent:** —

**PageQuery**

| Campo | Tipo |
|---|---|
| `page` (opcional) | number |
| `page_size` (opcional) | number |

**Platform:** "TIKTOK" \| "INSTAGRAM_REELS" \| "YOUTUBE_SHORTS"

**RenderResolution:** "720p" \| "1080p" \| "4K"

**Role:** "owner" \| "admin" \| "editor" \| "viewer"

**StoredEmail:** string

**UserRef**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `name` | string |
| `email` (opcional) | StoredEmail |

### `auth.ts`

**LoginRequest**

| Campo | Tipo |
|---|---|
| `email` | string |
| `password` | string |

**RegisterRequest**

| Campo | Tipo |
|---|---|
| `name` | string |
| `email` | string |
| `password` | string |
| `terms_accepted` | true |

**RegisterResponse**

| Campo | Tipo |
|---|---|
| `id` | string |
| `email` | StoredEmail |
| `is_email_verified` | boolean |
| `signup_nonce` | string |

**SignedOut**

| Campo | Tipo |
|---|---|
| `signed_in` | false |

**TokenPair**

| Campo | Tipo |
|---|---|
| `access` | string |
| `refresh` | string |

**VerifyEmailRequest**

| Campo | Tipo |
|---|---|
| `token` | string |
| `signup_nonce` (opcional) | string |

**VerifyEmailResult:** TokenPair \| SignedOut

### `users.ts`

**Me**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `email` | StoredEmail |
| `name` | string |
| `is_email_verified` | boolean |
| `tour_completed` | boolean |
| `terms_accepted_at` | IsoDateTime \\| null |
| `pending_email` (opcional) | StoredEmail \\| null |
| `onboarding_use_case` (opcional) | OnboardingUseCase \\| null |
| `onboarding` (opcional) | { has_project: boolean, has_brand_kit: boolean, has_social_account: boolean, has_invited_member: boolean } |
| `active_workspace_id` | Id \\| null |
| `workspaces` | WorkspaceSummary[] |

**NotificationPreferences**

| Campo | Tipo |
|---|---|
| `project_ready` | boolean |
| `render_finished` | boolean |
| `project_failed` | boolean |
| `post_failed` | boolean |
| `low_balance` | boolean |

**OnboardingUseCase:** "podcast" \| "gaming" \| "education" \| "other"

**UpdateMeRequest**

| Campo | Tipo |
|---|---|
| `name` (opcional) | string |
| `email` (opcional) | string \\| null |
| `current_password` (opcional) | string |
| `tour_completed` (opcional) | boolean |
| `onboarding_use_case` (opcional) | OnboardingUseCase |
| `active_workspace_id` (opcional) | Id |

**WorkspaceSummary**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `name` | string |
| `role` | Role |
| `plan` | { id: Id, name: string } \\| null |
| `available_balance` | Decimal |

### `workspaces.ts`

**InvitationPreview**

| Campo | Tipo |
|---|---|
| `workspace_id` | Id |
| `workspace_name` | string |
| `inviter_name` | string |
| `role` | MemberRole |
| `email` | StoredEmail |
| `status` | InvitationStatus |
| `has_account` | boolean |

**InvitationStatus:** "pending"

**InvitationToken**

| Campo | Tipo |
|---|---|
| `token` | string |

**InviteRequest**

| Campo | Tipo |
|---|---|
| `emails` | string[] |
| `role` | MemberRole |

**Member**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `user` | UserRef \\| null |
| `email` | StoredEmail |
| `role` | Role |
| `status` | MemberStatus |
| `joined_at` | IsoDateTime |
| `invited_by` (opcional) | UserRef \\| null |

**MembersResponse**

| Campo | Tipo |
|---|---|
| `members` | Member[] |
| `max_members` | number |
| `seats_used` | number |
| `limited_by` | SeatLimit \\| null |

**MemberStatus:** "pending" \| "active"

**SeatLimit:** { reason: "pending_plan", plan_name: string, effective_at: IsoDateTime } \| { reason: "pending_payment", plan_name: string, effective_at: null }

**Workspace**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `name` | string |
| `owner` | Id |
| `subscription_plan` | Id \\| null |
| `created_at` | IsoDateTime |
| `role` (opcional) | Role |
| `admins` (opcional) | { id: Id, name: string, role: Role }[] |

### `billing.ts`

**Estimate**

| Campo | Tipo |
|---|---|
| `base_cost` | Decimal |
| `add_ons_cost` | Decimal |
| `discount_rate` | Decimal |
| `discount_amount` | Decimal |
| `total` | Decimal |
| `available_balance` | Decimal |
| `balance_after` | Decimal |
| `sufficient` | boolean |
| `has_watermark` | boolean |
| `eta_seconds` | number \\| null |

**EstimateRequest**

| Campo | Tipo |
|---|---|
| `source` | "file" \\| "link" |
| `duration_seconds` (opcional) | number |
| `render_resolution` (opcional) | RenderResolution |
| `use_seo` (opcional) | boolean |
| `max_clips` (opcional) | number |

**Payment**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `status` | PurchaseStatus |
| `tokens` | number |
| `amount_usd` | Decimal |
| `plan_id` (opcional) | Id \\| null |
| `checkout_url` | string \\| null |
| `failure_reason` | string \\| null |
| `created_at` | IsoDateTime |
| `balance_after` | Decimal \\| null |

**Plan**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `name` | string |
| `max_video_duration_seconds` | number |
| `max_resolution` | RenderResolution |
| `has_watermark` | boolean |
| `allow_scheduling` | boolean |
| `allow_crossposting` | boolean |
| `has_seo_optimization` | boolean |
| `has_thumbnail_engine` | boolean |
| `allow_social_accounts` (opcional) | boolean |
| `base_discount_rate` | Decimal |
| `max_members` | number |
| `is_active` | boolean |
| `price_usd_monthly` | Decimal |
| `description` | string |
| `sort_order` | number |
| `is_recommended` | boolean |

**Pricing**

| Campo | Tipo |
|---|---|
| `base_cost_per_second_720p` | Decimal |
| `resolution_multipliers` | { 720p: Decimal, 1080p: Decimal, 4K: Decimal } |
| `feature_costs` | { seo_optimization: Decimal, ai_thumbnail: Decimal } |
| `link_flat_cost` | Decimal |
| `min_cost` | Decimal |
| `token_price_usd` | Decimal |
| `single_edit_max_duration_seconds` | number |
| `upload_max_duration_seconds` | number |
| `upload_max_size_bytes` | number |
| `upload_extensions` | string[] |
| `selection_criteria_max_chars` | number |
| `prompt_max_chars` | number |
| `auto_layout_enabled` (opcional) | boolean |
| `clip_length_enabled` (opcional) | boolean |
| `guided_zoom_enabled` (opcional) | boolean |

**PurchaseStatus:** "pending" \| "approved" \| "rejected"

**Subscription**

| Campo | Tipo |
|---|---|
| `plan` | Plan |
| `status` | "active" \\| "past_due" \\| "canceled" |
| `renews_at` | IsoDateTime \\| null |
| `pending_plan` | { id: Id, name: string, effective_at: IsoDateTime } \\| null |
| `pending_payment` (opcional) | { id: Id, plan_id: Id, plan_name: string, expires_at: IsoDateTime \\| null } \\| null |

**TokenPackage**

| Campo | Tipo |
|---|---|
| `id` | string |
| `tokens` | number |
| `price_usd` | Decimal |
| `discount_rate` | Decimal |

**TokenPackages**

| Campo | Tipo |
|---|---|
| `packages` | TokenPackage[] |
| `custom_price_per_token_usd` | Decimal |
| `custom_min_tokens` | number |
| `local_currency` | string |
| `usd_to_local_rate` | Decimal |

**TokenPurchase**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `status` | PurchaseStatus |
| `tokens` | number |
| `amount_usd` | Decimal |
| `plan_id` (opcional) | Id \\| null |
| `checkout_url` | string \\| null |
| `failure_reason` | string \\| null |
| `created_at` | IsoDateTime |
| `balance_after` | Decimal \\| null |

**Transaction**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `wallet` | Id |
| `created_by` | Id \\| null |
| `amount` | Decimal |
| `reserved_amount` | Decimal \\| null |
| `transaction_type` | TransactionType |
| `status` | TransactionStatus |
| `description` | string |
| `created_at` | IsoDateTime |
| `settled_at` | IsoDateTime \\| null |
| `kind` | TransactionKind |
| `created_by_detail` | UserRef \\| null |
| `project` | { id: Id, title: string } \\| null |
| `category` | "project" \\| "render" \\| "seo" \\| "purchase" \\| "other" |

**TransactionKind:** "purchase" \| "reserved" \| "charged" \| "refund" \| "released" \| "pending"

**TransactionKindTotal**

| Campo | Tipo |
|---|---|
| `count` | number |
| `amount` | Decimal |
| `partial_count` (opcional) | number |

**TransactionsQuery**

| Campo | Tipo |
|---|---|
| `page` (opcional) | number |
| `page_size` (opcional) | number |
| `kind` (opcional) | TransactionKind |
| `month` (opcional) | string |
| `project` (opcional) | Id |

**TransactionStatus:** "PENDING" \| "RESERVED" \| "COMPLETED" \| "FAILED"

**TransactionType:** "DEPOSIT" \| "SPEND" \| "REFUND"

**UsageDay**

| Campo | Tipo |
|---|---|
| `date` | string |
| `projects` | Decimal |
| `renders` | Decimal |
| `seo` | Decimal |

**Wallet**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `available_balance` | Decimal |
| `reserved_balance` | Decimal |
| `updated_at` | IsoDateTime |
| `spent_this_month` | Decimal |
| `low_balance_threshold` | Decimal |
| `reservations` | { transaction_id: Id, project_id: Id \\| null, project_title: string \\| null, amount: Decimal, created_at: IsoDateTime }[] |

### `projects.ts`

**ActivityItem**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `type` | "project_created" \\| "prompt_applied" \\| "review_ready" \\| "review_approved" \\| "render_finished" \\| "clip_edited" \\| "clip_retried" \\| "post_scheduled" \\| "post_published" \\| "post_failed" \\| "project_renamed" \\| "project_failed" \\| "tokens_reserved" \\| "tokens_charged" \\| "tokens_refunded" |
| `actor` | UserRef \\| null |
| `created_at` | IsoDateTime |
| `description` | string |
| `amount` | Decimal \\| null |
| `platform` (opcional) | Platform \\| null |
| `reservation_state` (opcional) | "reserved" \\| "charged" \\| "partially_charged" \\| "refunded" \\| null |

**ApprovedSegment**

| Campo | Tipo |
|---|---|
| `start` | number |
| `end` | number |
| `text` (opcional) | string |

**ApprovePaperEditRequest**

| Campo | Tipo |
|---|---|
| `approved_segments` | { start: number, end: number, text?: string, title?: string, clip_id?: Id }[] |

**ApprovePaperEditResponse**

| Campo | Tipo |
|---|---|
| `message` | string |
| `project_id` | Id |
| `final_cost` | Decimal |
| `transaction_id` | Id |

**AspectRatio:** "9:16" \| "1:1" \| "16:9"

**Clip**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `project` | Id |
| `title` | string |
| `s3_object_key` | string \\| null |
| `start_time` | number |
| `end_time` | number |
| `virality_score` | number |
| `ai_reasoning` | string |
| `selection_rubric` (opcional) | ClipRubric \\| null |
| `status` | ClipStatus |
| `created_at` | IsoDateTime |
| `layers` | ClipLayer[] |
| `preview_url` (opcional) | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_queued` (opcional) | boolean |
| `style_outdated` (opcional) | boolean |
| `error_code` (opcional) | string \\| null |
| `posts` (opcional) | ClipPostRef[] |

**ClipLayer**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `clip` | Id |
| `layer_type` | "text" \\| "image" \\| "video" \\| "audio" |
| `start_time` | number |
| `end_time` | number \\| null |
| `content` | string |
| `asset_file` | string \\| null |
| `config` | { [clave]: unknown } |
| `is_ai_generated` | boolean |
| `prompt_used` | string |

**ClipLength:** "auto" \| "short" \| "medium" \| "long"

**ClipPostRef**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `platform` | Platform |
| `status` | PostStatus |
| `publish_at` | IsoDateTime |

**ClipRubric**

| Campo | Tipo |
|---|---|
| `version` | number |
| `total` | number |
| `max` | number |
| `criteria` | { hook: RubricCriterion, context: RubricCriterion, payoff: RubricCriterion, emotion: RubricCriterion, shareability: RubricCriterion } |
| `topic` (opcional) | string |
| `matches_preference` (opcional) | boolean |
| `hook_moved_from` (opcional) | number |
| `hook_before` (opcional) | RubricCriterion |

**ClipStatus:** "draft" \| "rendering" \| "completed" \| "published" \| "failed"

**CostDetails**

| Campo | Tipo |
|---|---|
| `tokens_reserved` | Decimal |
| `transaction_id` | Id |

**CreateFromPromptRequest**

| Campo | Tipo |
|---|---|
| `title` (opcional) | string |
| `source_file` (opcional) | unknown |
| `video_url` (opcional) | string |
| `project_type` (opcional) | ProjectType |
| `editing_style` (opcional) | EditingStyle |
| `intelligence_level` (opcional) | IntelligenceLevel |
| `auto_render_bypass` (opcional) | boolean |
| `brand_kit` (opcional) | Id |
| `aspect_ratio` (opcional) | AspectRatio |
| `render_layout` (opcional) | Layout |
| `gameplay_position` (opcional) | Position |
| `camera_selection_position` (opcional) | Position |
| `manual_camera_x` (opcional) | number |
| `manual_camera_y` (opcional) | number |
| `manual_camera_zoom` (opcional) | number |
| `pip_corner` (opcional) | PipCorner |
| `trending_color` (opcional) | HexColor |
| `trending_text` (opcional) | string |
| `speaker_tracking` (opcional) | boolean |
| `add_subtitles` (opcional) | boolean |
| `subtitle_color` (opcional) | HexColor |
| `subtitle_words_per_segment` (opcional) | number |
| `subtitle_size` (opcional) | SubtitleSize |
| `subtitle_position` (opcional) | SubtitlePosition |
| `use_facetracking` (opcional) | boolean |
| `remove_silences` (opcional) | boolean |
| `max_clips` (opcional) | number |
| `selection_criteria` (opcional) | string |
| `clip_length` (opcional) | ClipLength |
| `use_seo` (opcional) | boolean |
| `render_resolution` (opcional) | RenderResolution |
| `prompt` | string |

**CreateFromPromptResponse**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `uploaded_by` | Id \\| null |
| `title` | string |
| `original_r2_key` | string \\| null |
| `proxy_r2_key` | string \\| null |
| `final_export_r2_key` | string \\| null |
| `project_type` | ProjectType |
| `editing_style` | EditingStyle |
| `intelligence_level` | IntelligenceLevel |
| `auto_render_bypass` | boolean |
| `brand_kit` | Id \\| null |
| `brand_kit_name` (opcional) | string |
| `aspect_ratio` | AspectRatio |
| `render_layout` | Layout |
| `gameplay_position` | Position |
| `camera_selection_position` | Position |
| `manual_camera_x` | number |
| `manual_camera_y` | number |
| `manual_camera_zoom` | number |
| `pip_corner` | PipCorner |
| `trending_color` | ColorValue |
| `trending_text` | string |
| `speaker_tracking` | boolean |
| `add_subtitles` | boolean |
| `subtitle_color` | ColorValue |
| `subtitle_with_emojis` | boolean |
| `subtitle_words_per_segment` | number |
| `subtitle_size` | SubtitleSize |
| `subtitle_position` | SubtitlePosition |
| `use_facetracking` | boolean |
| `remove_silences` | boolean |
| `source_file` | string \\| null |
| `video_url` | string \\| null |
| `metadata` | ProjectMetadata |
| `ai_rationale_log` | { [clave]: unknown } |
| `transcript_data` | TranscriptItem[] \\| null |
| `approved_segments` | ApprovedSegment[] \\| null |
| `status` | ProjectStatus |
| `pipeline_stage` | PipelineStage |
| `pipeline_stage_status` | PipelineStageStatus |
| `pipeline_attempts` | number |
| `pipeline_error_code` | string |
| `pipeline_error_at` | IsoDateTime \\| null |
| `created_at` | IsoDateTime |
| `clips` | Clip[] |
| `proxy_url` | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_outdated` (opcional) | boolean |
| `uploaded_by_detail` (opcional) | UserRef \\| null |
| `cost` (opcional) | ProjectCost \\| null |
| `stage_timings` (opcional) | { [clave]: StageTiming } |
| `eta_seconds` (opcional) | number \\| null |
| `retry` (opcional) | ProjectRetry \\| null |
| `rerender` (opcional) | { clip_ids: Id[], seconds: number } |
| `duration_seconds` (opcional) | number \\| null |
| `cost_details` | CostDetails |
| `message` | string |
| `prompt_config` | { status: "pending", detail: string } |

**CreateProjectRequest**

| Campo | Tipo |
|---|---|
| `title` (opcional) | string |
| `source_file` (opcional) | unknown |
| `video_url` (opcional) | string |
| `project_type` (opcional) | ProjectType |
| `editing_style` (opcional) | EditingStyle |
| `intelligence_level` (opcional) | IntelligenceLevel |
| `auto_render_bypass` (opcional) | boolean |
| `brand_kit` (opcional) | Id |
| `aspect_ratio` (opcional) | AspectRatio |
| `render_layout` (opcional) | Layout |
| `gameplay_position` (opcional) | Position |
| `camera_selection_position` (opcional) | Position |
| `manual_camera_x` (opcional) | number |
| `manual_camera_y` (opcional) | number |
| `manual_camera_zoom` (opcional) | number |
| `pip_corner` (opcional) | PipCorner |
| `trending_color` (opcional) | HexColor |
| `trending_text` (opcional) | string |
| `speaker_tracking` (opcional) | boolean |
| `add_subtitles` (opcional) | boolean |
| `subtitle_color` (opcional) | HexColor |
| `subtitle_words_per_segment` (opcional) | number |
| `subtitle_size` (opcional) | SubtitleSize |
| `subtitle_position` (opcional) | SubtitlePosition |
| `use_facetracking` (opcional) | boolean |
| `remove_silences` (opcional) | boolean |
| `max_clips` (opcional) | number |
| `selection_criteria` (opcional) | string |
| `clip_length` (opcional) | ClipLength |
| `use_seo` (opcional) | boolean |
| `render_resolution` (opcional) | RenderResolution |

**CreateProjectResponse**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `uploaded_by` | Id \\| null |
| `title` | string |
| `original_r2_key` | string \\| null |
| `proxy_r2_key` | string \\| null |
| `final_export_r2_key` | string \\| null |
| `project_type` | ProjectType |
| `editing_style` | EditingStyle |
| `intelligence_level` | IntelligenceLevel |
| `auto_render_bypass` | boolean |
| `brand_kit` | Id \\| null |
| `brand_kit_name` (opcional) | string |
| `aspect_ratio` | AspectRatio |
| `render_layout` | Layout |
| `gameplay_position` | Position |
| `camera_selection_position` | Position |
| `manual_camera_x` | number |
| `manual_camera_y` | number |
| `manual_camera_zoom` | number |
| `pip_corner` | PipCorner |
| `trending_color` | ColorValue |
| `trending_text` | string |
| `speaker_tracking` | boolean |
| `add_subtitles` | boolean |
| `subtitle_color` | ColorValue |
| `subtitle_with_emojis` | boolean |
| `subtitle_words_per_segment` | number |
| `subtitle_size` | SubtitleSize |
| `subtitle_position` | SubtitlePosition |
| `use_facetracking` | boolean |
| `remove_silences` | boolean |
| `source_file` | string \\| null |
| `video_url` | string \\| null |
| `metadata` | ProjectMetadata |
| `ai_rationale_log` | { [clave]: unknown } |
| `transcript_data` | TranscriptItem[] \\| null |
| `approved_segments` | ApprovedSegment[] \\| null |
| `status` | ProjectStatus |
| `pipeline_stage` | PipelineStage |
| `pipeline_stage_status` | PipelineStageStatus |
| `pipeline_attempts` | number |
| `pipeline_error_code` | string |
| `pipeline_error_at` | IsoDateTime \\| null |
| `created_at` | IsoDateTime |
| `clips` | Clip[] |
| `proxy_url` | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_outdated` (opcional) | boolean |
| `uploaded_by_detail` (opcional) | UserRef \\| null |
| `cost` (opcional) | ProjectCost \\| null |
| `stage_timings` (opcional) | { [clave]: StageTiming } |
| `eta_seconds` (opcional) | number \\| null |
| `retry` (opcional) | ProjectRetry \\| null |
| `rerender` (opcional) | { clip_ids: Id[], seconds: number } |
| `duration_seconds` (opcional) | number \\| null |
| `cost_details` | CostDetails |
| `message` | string |

**EditingStyle:** "dynamic" \| "minimalist" \| "vlog" \| "hormozi" \| "custom"

**IntelligenceLevel:** "fast" \| "smart"

**Layout:** "fill" \| "fit" \| "blurred" \| "split" \| "pip" \| "versus" \| "active" \| "reaction" \| "cinematic" \| "podcast" \| "trending" \| "guided_zoom" \| "auto"

**LinkProbe**

| Campo | Tipo |
|---|---|
| `video_url` | string |
| `provider` | string |
| `title` | string |
| `duration_seconds` | number |
| `thumbnail_url` | string \\| null |

**PaidActionResponse**

| Campo | Tipo |
|---|---|
| `message` | string |
| `final_cost` | Decimal |
| `transaction_id` | Id |

**PaperEditData**

| Campo | Tipo |
|---|---|
| `project_id` | Id |
| `title` | string |
| `status` | ProjectStatus |
| `proxy_url` | string \\| null |
| `transcript` | TranscriptItem[] \\| null |
| `ai_suggestions` | Clip[] |
| `metadata` | ProjectMetadata |

**PipCorner:** "bottom-right" \| "bottom-left" \| "top-right" \| "top-left"

**PipelineStage:** "uploaded" \| "audio_extracted" \| "transcribed" \| "moderated" \| "clips_selected" \| "render_dispatched" \| "completed" \| "partial" \| "failed"

**PipelineStageStatus:** { [clave]: StageStatus }

**Position:** "left" \| "center" \| "right"

**PostStatus:** "DRAFT" \| "SCHEDULED" \| "QUEUED" \| "PROCESSING" \| "PUBLISHED" \| "FAILED"

**Project**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `uploaded_by` | Id \\| null |
| `title` | string |
| `original_r2_key` | string \\| null |
| `proxy_r2_key` | string \\| null |
| `final_export_r2_key` | string \\| null |
| `project_type` | ProjectType |
| `editing_style` | EditingStyle |
| `intelligence_level` | IntelligenceLevel |
| `auto_render_bypass` | boolean |
| `brand_kit` | Id \\| null |
| `brand_kit_name` (opcional) | string |
| `aspect_ratio` | AspectRatio |
| `render_layout` | Layout |
| `gameplay_position` | Position |
| `camera_selection_position` | Position |
| `manual_camera_x` | number |
| `manual_camera_y` | number |
| `manual_camera_zoom` | number |
| `pip_corner` | PipCorner |
| `trending_color` | ColorValue |
| `trending_text` | string |
| `speaker_tracking` | boolean |
| `add_subtitles` | boolean |
| `subtitle_color` | ColorValue |
| `subtitle_with_emojis` | boolean |
| `subtitle_words_per_segment` | number |
| `subtitle_size` | SubtitleSize |
| `subtitle_position` | SubtitlePosition |
| `use_facetracking` | boolean |
| `remove_silences` | boolean |
| `source_file` | string \\| null |
| `video_url` | string \\| null |
| `metadata` | ProjectMetadata |
| `ai_rationale_log` | { [clave]: unknown } |
| `transcript_data` | TranscriptItem[] \\| null |
| `approved_segments` | ApprovedSegment[] \\| null |
| `status` | ProjectStatus |
| `pipeline_stage` | PipelineStage |
| `pipeline_stage_status` | PipelineStageStatus |
| `pipeline_attempts` | number |
| `pipeline_error_code` | string |
| `pipeline_error_at` | IsoDateTime \\| null |
| `created_at` | IsoDateTime |
| `clips` | Clip[] |
| `proxy_url` | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_outdated` (opcional) | boolean |
| `uploaded_by_detail` (opcional) | UserRef \\| null |
| `cost` (opcional) | ProjectCost \\| null |
| `stage_timings` (opcional) | { [clave]: StageTiming } |
| `eta_seconds` (opcional) | number \\| null |
| `retry` (opcional) | ProjectRetry \\| null |
| `rerender` (opcional) | { clip_ids: Id[], seconds: number } |
| `duration_seconds` (opcional) | number \\| null |

**ProjectCost**

| Campo | Tipo |
|---|---|
| `amount` | Decimal |
| `state` | "reserved" \\| "charged" \\| "refunded" |
| `transaction_id` | Id \\| null |

**ProjectListItem**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `uploaded_by` | Id \\| null |
| `title` | string |
| `original_r2_key` | string \\| null |
| `proxy_r2_key` | string \\| null |
| `final_export_r2_key` | string \\| null |
| `project_type` | ProjectType |
| `editing_style` | EditingStyle |
| `intelligence_level` | IntelligenceLevel |
| `auto_render_bypass` | boolean |
| `brand_kit` | Id \\| null |
| `brand_kit_name` (opcional) | string |
| `aspect_ratio` | AspectRatio |
| `render_layout` | Layout |
| `gameplay_position` | Position |
| `camera_selection_position` | Position |
| `manual_camera_x` | number |
| `manual_camera_y` | number |
| `manual_camera_zoom` | number |
| `pip_corner` | PipCorner |
| `trending_color` | ColorValue |
| `trending_text` | string |
| `speaker_tracking` | boolean |
| `add_subtitles` | boolean |
| `subtitle_color` | ColorValue |
| `subtitle_with_emojis` | boolean |
| `subtitle_words_per_segment` | number |
| `subtitle_size` | SubtitleSize |
| `subtitle_position` | SubtitlePosition |
| `use_facetracking` | boolean |
| `remove_silences` | boolean |
| `source_file` | string \\| null |
| `video_url` | string \\| null |
| `metadata` | ProjectMetadata |
| `approved_segments` | ApprovedSegment[] \\| null |
| `status` | ProjectStatus |
| `pipeline_stage` | PipelineStage |
| `pipeline_stage_status` | PipelineStageStatus |
| `pipeline_attempts` | number |
| `pipeline_error_code` | string |
| `pipeline_error_at` | IsoDateTime \\| null |
| `created_at` | IsoDateTime |
| `clips` | Clip[] |
| `proxy_url` | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_outdated` (opcional) | boolean |
| `uploaded_by_detail` (opcional) | UserRef \\| null |
| `cost` (opcional) | ProjectCost \\| null |
| `stage_timings` (opcional) | { [clave]: StageTiming } |
| `eta_seconds` (opcional) | number \\| null |
| `retry` (opcional) | ProjectRetry \\| null |
| `duration_seconds` (opcional) | number \\| null |

**ProjectMetadata**

| Campo | Tipo |
|---|---|
| `max_clips` (opcional) | number |
| `selection_criteria` (opcional) | string |
| `clip_length` (opcional) | ClipLength |
| `render_resolution` (opcional) | RenderResolution |
| `use_seo` (opcional) | boolean |
| `source_media` (opcional) | { duration_s: number, width: number, height: number, mime: string } |
| `priced_duration_s` (opcional) | number |
| `duration` (opcional) | number |
| `reservation_id` (opcional) | string |
| `render_reservation_id` (opcional) | string |
| `final_duration` (opcional) | number |
| `full_text` (opcional) | string |
| `pte_prompt` (opcional) | string |
| `pte_explicit` (opcional) | string[] |
| `pte` (opcional) | PteResult |
| `no_speech` (opcional) | boolean |
| `auto_render_skipped` (opcional) | "insufficient_funds" \\| "plan_limit" |
| `auto_render_reservation_id` (opcional) | string |
| `auto_render_seconds` (opcional) | number |
| `auto_render_clip_ids` (opcional) | string[] |

**ProjectRetry**

| Campo | Tipo |
|---|---|
| `attempt` | number |
| `max_attempts` | number |
| `next_attempt_at` | IsoDateTime \\| null |

**ProjectsQuery**

| Campo | Tipo |
|---|---|
| `page` (opcional) | number |
| `page_size` (opcional) | number |
| `status_group` (opcional) | ProjectStatusGroup |
| `search` (opcional) | string |
| `ordering` (opcional) | "-created_at" \\| "created_at" \\| "title" |

**ProjectsResponse**

| Campo | Tipo |
|---|---|
| `count` | number |
| `next` | string \\| null |
| `previous` | string \\| null |
| `results` | ProjectListItem[] |
| `status_counts` | ProjectStatusCounts |

**ProjectStatus:** "uploaded" \| "ingesting" \| "awaiting_approval" \| "rendering" \| "completed" \| "partial" \| "failed"

**ProjectStatusCounts**

| Campo | Tipo |
|---|---|
| `all` | number |
| `in_progress` | number |
| `to_review` | number |
| `ready` | number |
| `failed` | number |

**ProjectStatusGroup:** "all" \| "in_progress" \| "to_review" \| "ready" \| "failed"

**ProjectType:** "repurpose" \| "single_edit"

**PteResult**

| Campo | Tipo |
|---|---|
| `status` | "applied" \\| "empty" \\| "failed" |
| `applied` (opcional) | { [clave]: unknown } |
| `ignored` (opcional) | { field: string, reason: string, text?: string }[] |
| `error_code` (opcional) | string |

**RedispatchResponse**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `uploaded_by` | Id \\| null |
| `title` | string |
| `original_r2_key` | string \\| null |
| `proxy_r2_key` | string \\| null |
| `final_export_r2_key` | string \\| null |
| `project_type` | ProjectType |
| `editing_style` | EditingStyle |
| `intelligence_level` | IntelligenceLevel |
| `auto_render_bypass` | boolean |
| `brand_kit` | Id \\| null |
| `brand_kit_name` (opcional) | string |
| `aspect_ratio` | AspectRatio |
| `render_layout` | Layout |
| `gameplay_position` | Position |
| `camera_selection_position` | Position |
| `manual_camera_x` | number |
| `manual_camera_y` | number |
| `manual_camera_zoom` | number |
| `pip_corner` | PipCorner |
| `trending_color` | ColorValue |
| `trending_text` | string |
| `speaker_tracking` | boolean |
| `add_subtitles` | boolean |
| `subtitle_color` | ColorValue |
| `subtitle_with_emojis` | boolean |
| `subtitle_words_per_segment` | number |
| `subtitle_size` | SubtitleSize |
| `subtitle_position` | SubtitlePosition |
| `use_facetracking` | boolean |
| `remove_silences` | boolean |
| `source_file` | string \\| null |
| `video_url` | string \\| null |
| `metadata` | ProjectMetadata |
| `ai_rationale_log` | { [clave]: unknown } |
| `transcript_data` | TranscriptItem[] \\| null |
| `approved_segments` | ApprovedSegment[] \\| null |
| `status` | ProjectStatus |
| `pipeline_stage` | PipelineStage |
| `pipeline_stage_status` | PipelineStageStatus |
| `pipeline_attempts` | number |
| `pipeline_error_code` | string |
| `pipeline_error_at` | IsoDateTime \\| null |
| `created_at` | IsoDateTime |
| `clips` | Clip[] |
| `proxy_url` | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_outdated` (opcional) | boolean |
| `uploaded_by_detail` (opcional) | UserRef \\| null |
| `cost` (opcional) | ProjectCost \\| null |
| `stage_timings` (opcional) | { [clave]: StageTiming } |
| `eta_seconds` (opcional) | number \\| null |
| `retry` (opcional) | ProjectRetry \\| null |
| `rerender` (opcional) | { clip_ids: Id[], seconds: number } |
| `duration_seconds` (opcional) | number \\| null |
| `cost_details` (opcional) | CostDetails |

**RerenderRequest**

| Campo | Tipo |
|---|---|
| `editing_style` (opcional) | EditingStyle |
| `render_layout` (opcional) | Layout |
| `pip_corner` (opcional) | PipCorner |
| `trending_color` (opcional) | HexColor |
| `trending_text` (opcional) | string |
| `aspect_ratio` (opcional) | AspectRatio |
| `brand_kit` (opcional) | Id \\| null |
| `add_subtitles` (opcional) | boolean |
| `subtitle_color` (opcional) | HexColor |
| `subtitle_size` (opcional) | SubtitleSize |
| `subtitle_position` (opcional) | SubtitlePosition |
| `subtitle_words_per_segment` (opcional) | number |
| `use_facetracking` (opcional) | boolean |
| `remove_silences` (opcional) | boolean |

**RubricCriterion**

| Campo | Tipo |
|---|---|
| `score` | number |
| `reason` | string |

**StageStatus:** "pending" \| "running" \| "completed" \| "failed" \| "pending_capacity"

**StageTiming**

| Campo | Tipo |
|---|---|
| `started_at` | IsoDateTime \\| null |
| `finished_at` | IsoDateTime \\| null |
| `duration_s` | number \\| null |

**StopRenderResponse**

| Campo | Tipo |
|---|---|
| `message` | string |
| `stopped` | number |
| `finishing` | number |
| `refunded` | Decimal |
| `refund_pending` | Decimal |
| `project_status` | ProjectStatus |

**SubtitlePosition:** "top" \| "center" \| "bottom"

**SubtitleSize:** "small" \| "medium" \| "large"

**TranscriptItem**

| Campo | Tipo |
|---|---|
| `start` | number |
| `end` | number |
| `text` | string |

**UpdateProjectRequest**

| Campo | Tipo |
|---|---|
| `title` (opcional) | string |
| `brand_kit` (opcional) | Id \\| null |

**UploadTooLargeBody**

| Campo | Tipo |
|---|---|
| `error` | string |
| `code` | "file_too_large" |
| `limit_bytes` | number |

### `clips.ts`

**ClipPreview**

| Campo | Tipo |
|---|---|
| `preview_id` | Id |
| `clip_id` | Id |
| `status` | PreviewStatus |
| `url` | string \\| null |
| `expires_at` | IsoDateTime |
| `error_code` | string \\| null |
| `cost_tokens` | 0 |
| `simplified` | { height: number, face_tracking: boolean, silence_removal: boolean } |

**PreviewStatus:** "pending" \| "rendering" \| "ready" \| "failed"

**RetryClipResponse**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `project` | Id |
| `title` | string |
| `s3_object_key` | string \\| null |
| `start_time` | number |
| `end_time` | number |
| `virality_score` | number |
| `ai_reasoning` | string |
| `selection_rubric` (opcional) | ClipRubric \\| null |
| `status` | ClipStatus |
| `created_at` | IsoDateTime |
| `layers` | ClipLayer[] |
| `preview_url` (opcional) | string \\| null |
| `thumbnail_url` (opcional) | string \\| null |
| `render_queued` (opcional) | boolean |
| `style_outdated` (opcional) | boolean |
| `error_code` (opcional) | string \\| null |
| `posts` (opcional) | ClipPostRef[] |
| `final_cost` | Decimal |
| `transaction_id` | Id |

**UpdateClipRequest**

| Campo | Tipo |
|---|---|
| `title` (opcional) | string |
| `start_time` (opcional) | number |
| `end_time` (opcional) | number |

### `brandkits.ts`

**BrandKit**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `workspace` | Id |
| `user` | Id \\| null |
| `name` | string |
| `description` | string |
| `primary_font` | string \\| null |
| `secondary_font` | string \\| null |
| `primary_color` | ColorValue |
| `secondary_color` | ColorValue |
| `accent_color` | ColorValue |
| `watermark_logo` | string \\| null |
| `intro_video` | string \\| null |
| `outro_video` | string \\| null |
| `is_default` | boolean |
| `created_at` | IsoDateTime |
| `watermark_position` (opcional) | WatermarkPosition |
| `font_unusable` (opcional) | boolean |
| `logo_unusable` (opcional) | boolean |

**BrandKitInput**

| Campo | Tipo |
|---|---|
| `name` | string |
| `description` (opcional) | string |
| `primary_color` (opcional) | HexColor |
| `secondary_color` (opcional) | HexColor |
| `accent_color` (opcional) | HexColor |
| `primary_font` (opcional) | unknown \\| "" |
| `secondary_font` (opcional) | unknown \\| "" |
| `watermark_logo` (opcional) | unknown \\| "" |
| `intro_video` (opcional) | unknown \\| "" |
| `outro_video` (opcional) | unknown \\| "" |
| `is_default` (opcional) | boolean |
| `watermark_position` (opcional) | WatermarkPosition |

**WatermarkPosition:** "top_left" \| "top_right" \| "bottom_left" \| "bottom_right"

### `social.ts`

**CreatePostInput**

| Campo | Tipo |
|---|---|
| `video_clip` | Id |
| `platform` | Platform |
| `publish_at` (opcional) | IsoDateTime \\| null |
| `caption` (opcional) | string |
| `hashtags` (opcional) | string[] |
| `tiktok` (opcional) | TikTokOptions |
| `draft` (opcional) | boolean |
| `allow_empty_text` (opcional) | boolean |

**PostsQuery**

| Campo | Tipo |
|---|---|
| `page` (opcional) | number |
| `page_size` (opcional) | number |
| `status` (opcional) | PostStatus |
| `platform` (opcional) | Platform |
| `from` (opcional) | IsoDateTime |
| `to` (opcional) | IsoDateTime |
| `project` (opcional) | Id |
| `clip` (opcional) | Id |

**ScheduledPost**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `video_clip` | Id |
| `platform` | Platform |
| `publish_at` | IsoDateTime |
| `status` | PostStatus |
| `error_log` | string \\| null |
| `retry_count` | number |
| `generated_caption` | string \\| null |
| `generated_hashtags` | string[] \\| null |
| `created_at` | IsoDateTime |
| `updated_at` | IsoDateTime |
| `caption` | string |
| `hashtags` | string[] |
| `seo_status` | "none" \\| "pending" \\| "ready" \\| "failed" |
| `clip` | { id: Id, title: string, project_id: Id, project_title: string, duration_seconds: number, thumbnail_url: string \\| null } |
| `post_url` | string \\| null |
| `error_message` | string \\| null |
| `error_code` | string \\| null |
| `tiktok` | TikTokOptions \\| null |

**SocialAccount**

| Campo | Tipo |
|---|---|
| `platform` | Platform |
| `status` | SocialAccountStatus |
| `username` | string \\| null |
| `connected_at` | IsoDateTime \\| null |
| `limits` | { caption_max_chars: number, hashtags_max: number, max_duration_seconds: number, aspect_ratios: string[] } |
| `tiktok` | { privacy_options: TikTokPrivacy[], comment_disabled: boolean, duet_disabled: boolean, stitch_disabled: boolean } \\| null |

**SocialAccountStatus:** "connected" \| "expired" \| "disconnected"

**TikTokOptions**

| Campo | Tipo |
|---|---|
| `privacy_level` | TikTokPrivacy |
| `allow_comment` | boolean |
| `allow_duet` | boolean |
| `allow_stitch` | boolean |
| `brand_organic` | boolean |
| `branded_content` | boolean |

**TikTokPrivacy:** "PUBLIC_TO_EVERYONE" \| "MUTUAL_FOLLOW_FRIENDS" \| "FOLLOWER_OF_CREATOR" \| "SELF_ONLY"

**UpdatePostRequest**

| Campo | Tipo |
|---|---|
| `publish_at` (opcional) | IsoDateTime \\| null |
| `caption` (opcional) | string |
| `hashtags` (opcional) | string[] |
| `tiktok` (opcional) | TikTokOptions |
| `allow_empty_text` (opcional) | boolean |
| `replaces_ai_text` (opcional) | boolean |

### `notifications.ts`

**Notification**

| Campo | Tipo |
|---|---|
| `id` | Id |
| `type` | NotificationType |
| `title` | string |
| `body` | string |
| `created_at` | IsoDateTime |
| `read_at` | IsoDateTime \\| null |
| `project_id` | Id \\| null |
| `post_id` | Id \\| null |

**NotificationsResponse**

| Campo | Tipo |
|---|---|
| `unread_count` | number |
| `results` | Notification[] |

**NotificationType:** "project_ready" \| "render_finished" \| "project_failed" \| "post_failed" \| "low_balance" \| "payment_approved" \| "payment_rejected"

### `system.ts`

**SystemStatus**

| Campo | Tipo |
|---|---|
| `maintenance` | boolean |
| `maintenance_window` | { starts_at: IsoDateTime, ends_at: IsoDateTime } \\| null |

# Guía comentada de la integración de clientes

Barbarito recibe páginas de un sistema externo, adapta sus campos al formato interno y guarda cada fila recibida en `integracion_solicitud`. Después, el worker aplica los clientes elegibles al directorio `cliente_comercial`. Los casos que necesitan corrección quedan pendientes y pueden consultarse en la bandeja. Los números de cada apartado corresponden a las líneas del archivo enlazado.

**Recorrido:** pantalla → cola de consultas → lectura HTTP → adaptación de datos → solicitudes → validación para el lote → tabla temporal → `MERGE` → historial.

## 1. Lectura HTTP de la API externa

Archivo [external.py](../backend/app/modules/integraciones/external.py#L64-L105). `consultar` procesa **una respuesta HTTP**. La función que la llama recorre las páginas utilizando el cursor de la API.

- **64.** `def consultar(url, token)` recibe la URL completa del recurso y la clave del sistema externo.
- **65.** `destino_publico(url)` devuelve la URL analizada, el nombre del servidor y una dirección de red verificada. La función exige HTTPS, resuelve el dominio y rechaza direcciones privadas o reservadas. La conexión usa la dirección comprobada y verifica TLS con el nombre del servidor.
- **66.** `destino.path or '/'` usa la ruta de la URL. Si no hay una ruta explícita, utiliza la raíz.
- **67.** `if destino.query` comprueba si la URL incluye parámetros.
- **68.** Se anexan los parámetros a la ruta con `?`. Así se conservan valores como `limite=100` o `cursor=...`.
- **69.** `Accept: application/json` le indica al servidor que Barbarito espera datos en JSON.
- **70.** `if token` comprueba si hay una clave para autenticar la petición.
- **71.** La clave se envía en la cabecera `Authorization` con el prefijo `Bearer`. Se mantiene fuera de los parámetros de la URL.
- **72.** Se lee el máximo de bytes admitidos por respuesta. El valor predeterminado es 4 MiB y se puede configurar.
- **73.** `monotonic()` calcula el instante de corte para la lectura del cuerpo. Es un reloj de duración, por lo que el cálculo sigue siendo válido si cambia la hora del sistema.
- **74.** `ConexionVerificada` prepara la conexión HTTPS con el servidor y la dirección comprobada. Tiene, además, un timeout de socket configurado por separado.
- **75.** `try` delimita el bloque de red. Permite traducir excepciones y cerrar la conexión incluso si falla un paso posterior.
- **76.** `request('GET', ...)` envía la solicitud a la ruta y adjunta las cabeceras.
- **77.** `getresponse()` obtiene el estado y las cabeceras HTTP. La lectura del cuerpo se hace más adelante.
- **78.** Se comprueba si el servidor respondió `401` o `403`, estados asociados a autenticación o acceso denegado.
- **79.** Se lanza `BadGateway` con una explicación para revisar la clave o los permisos externos. El error que recibe Barbarito es distinto del estado original del proveedor.
- **80.** Se detecta el estado `204 No Content`.
- **81.** Para `204` se devuelve el servidor, la ruta y una lista vacía. Este caso se trata como una consulta sin datos.
- **82.** Se detecta `429` por límite de solicitudes o un error del servidor externo de la serie `5xx`.
- **83.** `FalloTemporal` marca el error como recuperable. El worker decide más adelante si programa otro intento.
- **84.** Se comprueba si queda algún estado diferente de `200 OK`.
- **85.** Se rechazan los demás estados, incluidos los redireccionamientos. El mensaje pide usar la URL final del recurso.
- **86.** `bytearray()` crea un búfer que acumulará los bytes de la respuesta.
- **87.** El bucle continúa mientras el tamaño acumulado esté dentro del límite.
- **88.** Antes de cada lectura se comprueba si ya venció el plazo del cuerpo.
- **89.** Cuando vence, `GatewayTimeout` comunica un tiempo de espera agotado. Las operaciones de socket también tienen su propio timeout.
- **90.** `read1(...)` lee hasta 65.536 bytes por vez. Cerca del límite, deja leer **un byte adicional** para detectar si el servidor envió más de lo permitido.
- **91.** Si la lectura devuelve un bloque vacío, el cuerpo terminó.
- **92.** `break` sale del bucle y pasa a revisar el tamaño final.
- **93.** `datos.extend(bloque)` añade el bloque al búfer de respuesta.
- **94.** Se comprueba si el tamaño final superó el máximo admitido.
- **95.** Si supera el máximo, la respuesta se rechaza y se solicita una página más pequeña.
- **96.** Este `try` permite tratar los errores de JSON de forma separada de los errores de conexión.
- **97.** `json.loads(datos)` convierte los bytes en estructuras de Python, como una lista o un diccionario. Devuelve una tupla con el servidor, la ruta sin parámetros y los datos analizados.
- **98.** Captura un JSON mal formado o una estructura tan anidada que desborda la recursión.
- **99.** Se devuelve un error comprensible. `from None` oculta el encadenamiento de la excepción interna.
- **100.** Si expira una operación de red, se captura `TimeoutError`.
- **101.** Convierte ese fallo a `GatewayTimeout` para que el worker aplique la política de reintentos.
- **102.** Captura otros errores de conexión, del protocolo HTTP o de codificación.
- **103.** Los convierte en `FalloTemporal`, con un mensaje que orienta a revisar la URL y el certificado.
- **104.** `finally` se ejecuta tanto si se devuelven datos como si ocurre una excepción.
- **105.** `conexion.close()` libera la conexión.

## 2. Adaptación de un alumno de AcadeSys

Archivo [acadesys.py](../backend/app/modules/integraciones/acadesys.py#L32-L48). `mapear` trabaja con **una fila en memoria**. El origen puede usar nombres de campos distintos de los que entiende Barbarito.

- **32.** `def mapear(fila)` recibe los datos de un alumno tal como llegaron desde AcadeSys.
- **33.** `isinstance(fila, dict)` verifica que la entrada pueda leerse como un objeto con campos.
- **34.** Si recibe, por ejemplo, una lista o un número, rechaza esa fila con `BadRequest`.
- **35.** Obtiene `idCliente`, el identificador que asignó AcadeSys.
- **36.** Obtiene `version`, un valor que el origen proporciona con la fila.
- **37.** Exige que el identificador sea texto y que, después de recortar espacios exteriores, tenga entre 1 y 120 caracteres.
- **38.** Si la condición falla, la fila se registra como inválida durante la preparación.
- **39.** Exige una cadena de 64 caracteres hexadecimales. Esta línea verifica el formato de la versión que envía el origen.
- **40.** Si la versión falta o es incorrecta, rechaza el registro.
- **41.** Prepara un generador con el nombre y los apellidos por separado, por si hay que armar el nombre completo.
- **42.** Usa `nombreCompleto` cuando tiene un valor utilizable según la condición de Python. Si está vacío o ausente, une las partes que sean texto y contengan algo después de recortarlas.
- **43.** Abre el diccionario con los nombres de campo que espera Barbarito.
- **44.** Guarda el resultado del paso anterior en `nombre`.
- **45.** Traduce `tipoDocumento` y `numeroDocumento` a `tipo_documento` y `numero_documento`. Si falta alguno, `.get()` devuelve `None`.
- **46.** Traduce `correo` a `email` y `celular` a `telefono`.
- **47.** Cierra el diccionario. En este adaptador la dirección no forma parte de los campos mapeados.
- **48.** Devuelve tres valores. El cliente adaptado, el identificador sin espacios externos y la versión en minúsculas. El DNI y el identificador externo tienen propósitos distintos. El DNI sirve para identificar la ficha del directorio y el ID externo para rastrear al alumno en AcadeSys.

## 3. Preparación y guardado de una página

Archivo [routes.py](../backend/app/modules/integraciones/routes.py#L667-L731). `registrar_pagina` valida y guarda solicitudes en `integracion_solicitud`. En modo masivo trabaja con SQL de inserción por bloques y reserva la comparación con el directorio para la etapa del `MERGE`.

- **667.** Recibe el trabajo, el host y las listas del origen. Modifica `resumen` y `errores` que ya le pasó el llamador. El `*` hace obligatorio llamar al parámetro final por nombre, por ejemplo `masiva=True`.
- **668.** Recorta el host a 120 caracteres para ajustarlo a la columna `origen` de la solicitud.
- **669.** Recorre cada colección, por ejemplo `clientes` o `proveedores`. Aquí `nombre` es el nombre de la colección.
- **670.** `setdefault` recupera el contador acumulado para esa colección o lo crea si esta es su primera página.
- **671.** Inicializa también los contadores de cambios, filas inválidas y duplicados idénticos de la respuesta.
- **672.** Calcula el número inicial de fila usando el total recibido antes de esta página. Así la numeración continúa de una página a la siguiente.
- **673.** Suma al total todas las filas recibidas, incluso las que después se rechazarán.
- **674.** `vistos` guarda las representaciones de las filas aceptadas de esta colección en la página actual. El conjunto vuelve a crearse al procesar otra página.
- **675.** `pendientes` reúne los datos que luego se insertarán en bloque.
- **676.** `enumerate(filas, inicio)` entrega tanto el número de fila como el contenido original.
- **677.** El `try` permite rechazar una fila problemática y seguir procesando las demás.
- **678.** Decide si debe usar el adaptador específico de AcadeSys.
- **679.** Extrae los datos adaptados, el ID externo y la versión del alumno.
- **680.** `clientes.validar` revisa el registro base. Comprueba el nombre, tipos y longitudes, y el formato del documento si existe. En esta fase puede aceptar la ausencia de documento.
- **681.** Adjunta los datos de trazabilidad de AcadeSys dentro de la solicitud.
- **682.** Comprueba si el tipo de persona se deduce del documento que llegó.
- **683.** Si no se deduce, quita el valor de tipo de persona por defecto. La fila queda sin clasificación automática.
- **684.** Abre la ruta para APIs distintas de AcadeSys.
- **685.** `datos_visibles` conserva únicamente los campos reconocidos para la colección y comprueba la forma de los datos.
- **686.** Si la fila genérica representa a un cliente, aplica las reglas del directorio de clientes.
- **687.** Normaliza y valida los datos base del cliente genérico.
- **688.** Comprueba que el resultado de la adaptación contenga algún campo reconocido.
- **689.** Si queda vacío, registra un error de fila.
- **690.** Convierte los datos a una cadena JSON estable. Las claves se ordenan y se eliminan espacios de separación. Esta «huella» es una representación del contenido completo, no un hash criptográfico.
- **691.** Comprueba si esa misma representación ya fue aceptada en la página.
- **692.** Si se repite, aumenta el contador de duplicados de respuesta.
- **693.** Omite ese duplicado y continúa con la siguiente fila.
- **694.** Crea una solicitud con un UUID nuevo, el local de la consulta, el host de origen y el tipo de registro.
- **695.** La clave combina el identificador del trabajo con el número de fila. También se guarda la relación con la consulta que originó el registro.
- **696.** Comprueba si se está usando el procesamiento masivo.
- **697.** En ese modo marca la fila como `POR_COMPARAR` y difiere la búsqueda del cliente existente a la aplicación por lote.
- **698.** En modo no masivo, toma la ruta de comparación individual de clientes.
- **699.** `candidato_cliente` evalúa si el cliente es nuevo, si hay datos que cambiar o si ya está registrado. Los guiones bajos descartan dos valores que el llamador no necesita aquí.
- **700.** Abre el caso restante, correspondiente a proveedores.
- **701.** Extrae el RUC de `datos_comerciales`. Usa un diccionario vacío si esa sección no existe.
- **702.** Con un RUC ya registrado marca el proveedor como repetido. En los demás casos lo considera nuevo para revisión.
- **703.** Deja el enlace a un registro destino vacío en esa ruta de proveedores.
- **704.** Captura datos incorrectos o conflictos detectados durante esta preparación.
- **705.** Aumenta el contador de filas inválidas.
- **706.** Limita a 200 el detalle de errores que se conserva para la consulta. El contador sigue incluyendo todas las filas inválidas.
- **707.** Anota la colección, el número de fila y la razón que comunicó la validación.
- **708.** Salta esa fila. El resto de la página continúa.
- **709.** Añade la huella al conjunto después de que la fila superó la preparación.
- **710.** Una fila encontrada como idéntica se marca `YA_REGISTRADO`. Las demás entran como `PENDIENTE` antes de resolver su destino.
- **711.** Comprueba si se trata del caso ya registrado.
- **712.** Guarda el identificador del registro existente si esa ruta lo devolvió.
- **713.** Añade un mensaje que explica el resultado.
- **714.** Inicia una lista de eventos con el primer evento de la solicitud.
- **715.** Registra qué usuario inició la consulta y la fecha de recepción en UTC.
- **716.** Marca la acción como `consultar` y guarda el estado de la fila en ese momento.
- **717.** Guarda el mensaje específico cuando existe y utiliza un mensaje de recepción en los demás casos.
- **718.** Cierra el objeto del evento y la lista.
- **719.** Comprueba si debe preparar una inserción por bloque.
- **720.** Añade un diccionario a la lista que espera la escritura en bloque.
- **721.** Incluye el identificador de solicitud, el local, el origen y el tipo.
- **722.** Incluye la clave, los datos y la consulta a la cual pertenece la fila.
- **723.** Incluye el estado y el primer evento de auditoría.
- **724.** Cierra la entrada preparada para inserción.
- **725.** Abre el caso no masivo.
- **726.** Añade el objeto a la sesión de SQLAlchemy para que se guarde en la transacción.
- **727.** Empieza a traducir el modo de comparación a la clave de contador correspondiente.
- **728.** En modo masivo, `POR_COMPARAR` se cuenta como `por_comparar` hasta que el lote produzca su resultado.
- **729.** Incrementa el contador elegido. Si no se había utilizado, comienza en cero.
- **730.** Recorre la lista a saltos de 500 para limitar el tamaño de cada sentencia.
- **731.** Ejecuta un `INSERT` con hasta 500 solicitudes en una misma sentencia. Esta escritura guarda las filas recibidas. El directorio se actualiza en una operación posterior.

## 4. Validación para aplicar un cliente al directorio

Archivo [lotes.py](../backend/app/modules/integraciones/lotes.py#L12-L24). Aquí se decide si un registro preparado cumple las condiciones para enviarlo al `MERGE`.

- **12.** `validar_cliente` recibe los datos y una opción que exige resolver la clasificación de persona cuando no se puede inferir automáticamente.
- **13.** Reutiliza `validar` del directorio. Obtiene valores normalizados y verifica nombre, tipo y número de documento según las reglas base.
- **14.** Comprueba que el registro tenga un número de documento informado.
- **15.** Sin ese dato, la fila queda fuera del lote. El llamador conserva el motivo en la solicitud.
- **16.** Si la clasificación es exigida y el documento no permite inferirla, pasa a comprobar lo que envió el origen o corrigió el operador.
- **17.** Exige que ese valor explícito sea `NATURAL` o `JURIDICA`.
- **18.** Si falta una opción aceptada, la fila queda pendiente por clasificación.
- **19.** Si hay correo, revisa su forma. El patrón exige texto antes de `@`, un dominio con punto y contenido tras el punto. La expresión `\.` representa un punto literal.
- **20.** Si la forma es incorrecta, el mensaje indica corregir el correo o dejarlo vacío. El correo es opcional.
- **21.** Si hay teléfono, acepta un `+` inicial opcional y permite dígitos, espacios, paréntesis, puntos y guiones.
- **22.** Cuenta solo los dígitos con `isdigit()` y exige entre 6 y 15. El formato visual del teléfono puede incluir separadores.
- **23.** Si alguna comprobación del teléfono falla, la fila queda pendiente y el usuario puede corregir el número o vaciarlo.
- **24.** Devuelve el cliente normalizado. La dirección es opcional y se controla con las reglas base de texto y longitud.

Estos controles comprueban **formato y consistencia interna**. Por ejemplo, un DNI de ocho dígitos puede tener formato correcto sin que el número le pertenezca a la persona indicada.

## 5. Worker que coordina la consulta y la aplicación

Archivo [routes.py](../backend/app/modules/integraciones/routes.py#L734-L780). El worker ejecuta esta función repetidamente. Cada invocación toma hasta un trabajo disponible.

- **734.** Define la función que intenta procesar la siguiente consulta de la cola.
- **735.** Construye un `SELECT` de trabajos de integración y pide a SQLAlchemy el objeto de la primera fila devuelta.
- **736.** Admite trabajos recién puestos en cola o que esperan un reintento.
- **737.** Solo toma trabajos cuyo momento programado ya llegó según el reloj de PostgreSQL.
- **738.** Ordena por fecha programada y después por ID para desempatar. Limita la selección a un trabajo.
- **739.** `FOR UPDATE SKIP LOCKED` bloquea la fila elegida y salta trabajos que otro worker haya bloqueado.
- **740.** Comprueba si encontró un trabajo disponible.
- **741.** Si no encuentra ninguno, termina la transacción abierta por la consulta.
- **742.** Devuelve `False` para que el proceso que llama pueda esperar antes de volver a revisar la cola.
- **743.** Lee el indicador de consulta masiva antes de que el resumen se reemplace por el resultado real.
- **744.** Aumenta en uno los intentos de procesar la consulta completa. El contador no equivale al número de páginas HTTP.
- **745.** Abre el bloque que gestiona los errores de la consulta externa y de la preparación.
- **746.** `begin_nested()` crea un punto de guardado de PostgreSQL dentro de la transacción. Si falla esta etapa, se puede revertir lo preparado durante el intento.
- **747.** Llama a `ejecutar_consulta`, que descarga y registra las páginas. Guarda los conteos, los errores por fila y el cursor de continuación.
- **748.** Captura las excepciones HTTP que el módulo expone para estos fallos.
- **749.** Registra el código comunicado por la excepción.
- **750.** Guarda la descripción que podrá mostrarse en el historial.
- **751.** Autoriza reintento si el fallo es temporal o un timeout y todavía no se alcanzó el máximo de intentos.
- **752.** Cambia el trabajo a `REINTENTO`.
- **753.** Multiplica la espera inicial por el número de intento. Con los valores predeterminados, después del primer fallo espera 30 segundos y después del segundo, 60.
- **754.** Calcula la próxima fecha programada en UTC.
- **755.** Entra en el caso de fallo definitivo o de intentos agotados.
- **756.** Marca la consulta como `FALLIDA`.
- **757.** Elimina su programación.
- **758.** Retira la URL almacenada del trabajo terminado con fallo.
- **759.** Retira la credencial cifrada del trabajo, que ya no necesita llamar al origen.
- **760.** El `else` se ejecuta si la etapa de consulta y preparación terminó sin lanzar una excepción.
- **761.** Marca la lectura como `RESPONDIO`, registra el código exitoso de Barbarito y limpia cualquier mensaje de un intento anterior.
- **762.** Quita la fecha de ejecución porque ya se procesó ese trabajo.
- **763.** Solo activa el `MERGE` automático en el modo masivo cuando el resumen incluye clientes.
- **764.** Abre un bloque de manejo específico para fallos de la aplicación al directorio.
- **765.** Crea un segundo punto de guardado. Si falla el `MERGE`, la lectura y las solicitudes recibidas se pueden conservar.
- **766.** `lotes.aplicar` recoge las solicitudes del trabajo, valida las filas y llama al procedimiento SQL con los clientes elegibles.
- **767.** Prepara un nuevo resumen manteniendo el resto de las colecciones.
- **768.** Copia los conteos de clientes y les agrega el resultado del lote.
- **769.** Cierra ambos diccionarios. Asignar un objeto nuevo permite persistir el resumen actualizado.
- **770.** Captura fallos de base de datos de la etapa de aplicación.
- **771.** Registra en el log la clase del error. Esta llamada no imprime el cuerpo recibido ni el texto SQL de la excepción.
- **772.** Guarda un mensaje que distingue la recepción exitosa del fallo al aplicar.
- **773.** Prepara una copia del resumen existente.
- **774.** Añade `aplicacion_error` a los clientes para mostrar la posibilidad de reintentar desde la interfaz.
- **775.** Cierra el resumen actualizado.
- **776.** Comprueba si queda un cursor pendiente para continuar.
- **777.** Si no queda cursor, limpia la URL del trabajo.
- **778.** También limpia su credencial cifrada. Si quedó cursor, se conservan los datos necesarios para pedir otra página.
- **779.** `commit()` confirma el resultado de la transacción, incluidos los estados, las solicitudes y las operaciones aplicadas con éxito.
- **780.** Devuelve `True` porque sí tomó un trabajo. El trabajo puede haber terminado, fallado o quedado programado para reintento.

## 6. SQL del MERGE y auditoría de las solicitudes

Archivo [20261201_integraciones_merge_clientes.sql](../database/migrations/20261201_integraciones_merge_clientes.sql#L52-L129). Antes del fragmento adjunto, el procedimiento recibe el lote JSON, lo convierte en filas y prepara una tabla temporal. Excluye grupos con datos contradictorios y asigna `posicion` a las filas con el mismo tipo y número de documento. Esto permite seleccionar una fila representativa para el `MERGE` y conservar la relación de las demás filas con la solicitud original. [Preparación previa del lote](../database/migrations/20261201_integraciones_merge_clientes.sql#L1-L50)

### Cambios en el directorio

- **52.** `WITH cambios AS (` define una expresión común de tabla, o CTE, llamada `cambios`. Contendrá lo que devuelva `RETURNING` tras el `MERGE`.
- **53.** `MERGE INTO public.cliente_comercial c` declara la tabla destino. `c` es el alias del cliente en el directorio.
- **54.** `USING` comienza la selección de columnas del origen. `id` es el identificador de la solicitud, distinto del identificador final del cliente.
- **55.** Usa la tabla temporal de la sesión y solo envía la fila de `posicion = 1` de cada documento. Llama `e` a esa fila de entrada.
- **56.** El cruce empieza comparando el tipo de documento. Un DNI y un RUC se tratan como documentos distintos.
- **57.** Recorta espacios exteriores y normaliza a mayúsculas el número del directorio antes de compararlo con el número de entrada ya normalizado.
- **58.** Exige que el documento del directorio tenga contenido. `nullif(..., '')` convierte un texto vacío a `NULL`.
- **59.** Si la fila coincide, la actualización solo puede avanzar si también coincide el tipo de persona.
- **60.** Normaliza el nombre registrado. Recorta los extremos, reemplaza secuencias de espacios por un espacio y pasa el resultado a minúsculas.
- **61.** Compara ese resultado con el nombre de entrada usando la misma normalización. Una discrepancia real de nombre queda fuera de la actualización automática.
- **62.** Construye una tupla con los tres datos de contacto actuales.
- **63.** `IS DISTINCT FROM` compara esa tupla con la propuesta efectiva y maneja correctamente los `NULL`. Cada `coalesce` toma el valor de entrada si está informado o conserva el valor actual.
- **64.** Cuando las condiciones anteriores se cumplen, actualiza correo y teléfono aplicando la misma regla de conservar valores existentes ante una entrada nula.
- **65.** Actualiza la dirección con esa misma regla. Esta rama solo modifica campos de contacto.
- **66.** `WHEN NOT MATCHED THEN INSERT` abre la rama de alta para documentos elegibles que no coinciden con el directorio.
- **67.** Enumera las columnas que se guardarán en la ficha nueva.
- **68.** Genera un UUID interno con `gen_random_uuid()`, usa el local del lote y copia el nombre, tipo de persona y tipo de documento recibidos.
- **69.** Completa el documento normalizado y los datos de contacto. Las columnas opcionales pueden quedar en `NULL`.
- **70.** `RETURNING WITH` da nombres a las versiones anterior y posterior de las filas que sufrieron una acción.
- **71.** Devuelve el ID de la solicitud, el ID del cliente y la acción efectiva de PostgreSQL, `INSERT` o `UPDATE`.
- **72.** Para una actualización, inicia un arreglo con los nombres de los campos modificados.
- **73.** Agrega `email` si el valor anterior y el posterior son diferentes.
- **74.** Agrega `telefono` bajo la misma condición.
- **75.** Agrega `direccion` si su valor cambió.
- **76.** `array_remove` quita los marcadores nulos de los campos que no cambiaron. En las inserciones devuelve un arreglo de texto vacío.

Un cliente existente con los mismos datos de contacto no genera un `UPDATE`. Por eso, repetir el lote puede dejar el directorio sin cambios. [Documentación de MERGE en PostgreSQL 18](https://www.postgresql.org/docs/18/sql-merge.html)

### Identificación de las solicitudes resueltas

- **77.** Cierra `cambios` y comienza la CTE `resueltos`, donde se determina qué resultado corresponde a cada solicitud elegible.
- **78.** Para cada solicitud busca el primer ID de cliente disponible. Puede venir de su propia acción, de un cliente que ya existía o de la acción de la fila representativa del mismo documento.
- **79.** Toma los campos modificados de esa solicitud si tuvo acción directa. En los demás casos utiliza un arreglo vacío.
- **80.** Traduce `INSERT` a `AGREGADO` y `UPDATE` a `ACTUALIZADO`.
- **81.** Si una fila elegible quedó vinculada sin una acción propia, se marca como `YA_REGISTRADO`.
- **82.** Lee **todas** las filas elegibles de la tabla temporal. Aquí también cuentan las filas repetidas de un documento que no fueron enviadas al `MERGE`.
- **83.** Une cada solicitud con su propia acción, si la hubo.
- **84.** Busca además la fila representativa de su documento mediante otra referencia a la tabla temporal.
- **85.** Exige el mismo tipo y número de documento y selecciona la fila que recibió `posicion = 1`.
- **86.** Une esa fila representativa con la acción que devolvió `MERGE`, si la hubo.
- **87.** Busca en el directorio una ficha que ya existiera bajo el mismo tipo de documento.
- **88.** Completa el cruce por número normalizado y descarta documentos vacíos.
- **89.** Conserva la fila si su propia acción o la de su representante devuelve un ID de cliente.
- **90.** También puede conservarla si ya existía una ficha con el mismo tipo de persona e identidad compatible.
- **91.** Termina la comparación de nombres usando espacios y mayúsculas normalizados.

Las CTE de esta sentencia comparten una misma vista de los datos. Por eso, el ID creado en el `MERGE` se comunica con `RETURNING` y se lee mediante `cambios`. Una nueva búsqueda en la tabla destino dentro de la misma sentencia no cumple esa función. [Documentación de WITH en PostgreSQL 18](https://www.postgresql.org/docs/18/queries-with.html#QUERIES-WITH-MODIFYING)

### Escritura de la traza y conteo del lote

- **92.** Cierra `resueltos` y abre la CTE `solicitudes`, que actualiza la bandeja.
- **93.** Selecciona `public.integracion_solicitud` como tabla destino de esta actualización y usa el alias `s`.
- **94.** Guarda el estado final, vincula el UUID del directorio como texto y limpia el mensaje anterior del registro resuelto.
- **95.** Registra la hora de la sentencia y el usuario asociado a la aplicación.
- **96.** Recupera el arreglo de eventos ya guardado. Si fuera nulo, usa un arreglo vacío y concatena el evento nuevo con `||`.
- **97.** El evento identifica al usuario, la fecha y la acción `aplicar_lote`.
- **98.** Completa el evento con el estado y los nombres de los campos modificados.
- **99.** Usa `resueltos` como origen de los valores y cruza por el ID de solicitud.
- **100.** Devuelve el nuevo estado de cada solicitud actualizada para construir los conteos.
- **101.** Cierra la última CTE.
- **102.** Abre un objeto JSON con el resultado del lote.
- **103.** `FILTER` hace que este contador incluya solo solicitudes con estado `AGREGADO`.
- **104.** Cuenta las solicitudes que cambiaron a `ACTUALIZADO`.
- **105.** Cuenta las solicitudes resueltas como `YA_REGISTRADO`, incluidos duplicados compatibles del lote.
- **106.** Resta del tamaño del lote SQL el número de solicitudes resueltas. Así calcula cuántas filas enviadas al procedimiento quedaron omitidas.
- **107.** Asigna el JSON a la variable de salida `resultado`. Python suma también las filas que había excluido antes de llamar al procedimiento.

### Motivo de las excepciones y cierre

- **109.** Inicia una segunda sentencia SQL para marcar las solicitudes del lote que siguieron pendientes.
- **110.** Escribe el motivo de incompatibilidad en el campo de mensaje.
- **111.** Añade un evento al arreglo de auditoría existente. La operación conserva los eventos anteriores.
- **112.** El evento vincula la exclusión con un usuario, la fecha de la sentencia y la acción `pendiente_validacion`.
- **113.** Mantiene el estado `PENDIENTE` y guarda un mensaje sobre datos contradictorios.
- **114.** `jsonb_to_recordset(lote)` vuelve a leer el arreglo de entrada y aquí extrae solo el ID de cada solicitud.
- **115.** Afecta únicamente solicitudes del lote que todavía tienen estado `PENDIENTE`.
- **116.** Evita sobrescribir el mismo mensaje y duplicar ese evento cada vez que se intenta ejecutar el lote con la misma discrepancia.
- **118.** Elimina la tabla temporal después de usarla. La tabla también está definida como `ON COMMIT DROP`.
- **119.** `END` cierra el cuerpo PL/pgSQL del procedimiento.
- **120.** `$$;` cierra la cadena que contiene el procedimiento y termina la instrucción que lo define.
- **122.** Revoca el permiso de ejecución de `PUBLIC`. Así se controla a qué roles se les concede `EXECUTE`.
- **123.** `DO $$` inicia un bloque de instalación que se ejecuta al aplicar la migración.
- **124.** `BEGIN` comienza las instrucciones de ese bloque.
- **125.** Comprueba si existe el rol `multi` en el catálogo de PostgreSQL.
- **126.** Si existe, concede a ese rol permiso para llamar al procedimiento con la firma indicada.
- **127.** `END IF` cierra la condición sobre la existencia del rol.
- **128.** `END` cierra el bloque de instalación.
- **129.** `$$;` termina la instrucción `DO`.

## Ejemplo para explicar el flujo

Imagina una página con cuatro solicitudes ficticias. Una trae un DNI nuevo, otra trae un documento existente con el mismo nombre y un teléfono nuevo, otra trae un documento existente con un nombre distinto y la última llega sin documento.

| Fila | Dónde se decide su destino | Resultado |
|---|---|---|
| Documento nuevo | Rama `WHEN NOT MATCHED` | Se incorpora al directorio y la solicitud queda **Agregada**. |
| Misma identidad y teléfono nuevo | Rama `WHEN MATCHED` | Se actualiza el teléfono. Si el correo viene vacío, se conserva el anterior. La traza registra **Teléfono**. |
| Mismo documento, nombre distinto | Preparación de la tabla temporal | Se conserva la ficha anterior y la solicitud queda **Pendiente** por conflicto. |
| Sin documento | Validación de `lotes.py` | La solicitud sigue en la bandeja con el motivo **Falta el tipo y número de documento**. |

En la exposición puedes mostrar tres puntos en ese orden. **La lectura ocurre en el backend**, las solicitudes se escriben en grupos de hasta 500 y **PostgreSQL aplica el lote por documento**. El historial explica qué ocurrió con cada solicitud.

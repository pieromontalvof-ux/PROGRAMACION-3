CREATE OR REPLACE PROCEDURE public.integracion_merge_clientes(
    IN lote jsonb, IN local_alta integer, IN usuario_revision integer, INOUT resultado jsonb
)
LANGUAGE plpgsql SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp
AS $$
BEGIN
    -- Serialize batches. The unique document index also protects concurrent manual inserts.
    PERFORM pg_advisory_xact_lock(20261201, 1);
    CREATE TEMP TABLE integracion_clientes_lote ON COMMIT DROP AS
    WITH entradas AS (
        SELECT r.id, r.origen, r.externo, r.nombre, r.tipo_persona, r.tipo_documento,
               upper(btrim(r.numero_documento)) AS documento, r.email, r.telefono, r.direccion
        FROM jsonb_to_recordset(lote) AS r(id text, origen text, externo text, nombre text,
            tipo_persona text, tipo_documento text, numero_documento text, email text, telefono text, direccion text)
    ), compatibles AS (
        SELECT tipo_documento, documento
        FROM entradas
        GROUP BY tipo_documento, documento
        HAVING count(DISTINCT (nombre, tipo_persona, email, telefono, direccion)) = 1
    ), identidades AS (
        SELECT origen, externo
        FROM entradas WHERE externo IS NOT NULL
        GROUP BY origen, externo
        HAVING count(DISTINCT (tipo_documento, documento)) > 1
    )
    SELECT e.id, e.nombre, e.tipo_persona, e.tipo_documento, e.documento, e.email,
           e.telefono, e.direccion,
           row_number() OVER (PARTITION BY e.tipo_documento, e.documento ORDER BY e.id) AS posicion
    FROM entradas e
    JOIN compatibles USING (tipo_documento, documento)
    WHERE NOT EXISTS (
        SELECT 1 FROM identidades i WHERE i.origen = e.origen AND i.externo = e.externo
    ) AND NOT EXISTS (
        SELECT 1 FROM public.cliente_comercial existente
        WHERE existente.tipo_documento = e.tipo_documento
          AND upper(btrim(existente.numero_documento)) = e.documento
          AND nullif(btrim(existente.numero_documento), '') IS NOT NULL
          AND (lower(regexp_replace(btrim(existente.nombre), '[[:space:]]+', ' ', 'g')), existente.tipo_persona)
              IS DISTINCT FROM (lower(regexp_replace(btrim(e.nombre), '[[:space:]]+', ' ', 'g')), e.tipo_persona)
    ) AND NOT EXISTS (
        SELECT 1
        FROM public.integracion_solicitud s
        JOIN public.cliente_comercial c ON c.id_cliente::text = s.id_registro
        WHERE e.externo IS NOT NULL AND s.origen = e.origen AND s.tipo = 'clientes'
          AND s.estado IN ('AGREGADO', 'ACTUALIZADO', 'YA_REGISTRADO')
          AND s.datos->'acadesys'->>'idCliente' = e.externo
          AND (c.tipo_documento, upper(btrim(c.numero_documento)))
              IS DISTINCT FROM (e.tipo_documento, e.documento)
    );

    -- Crea un resultado intermedio llamado cambios para usar más abajo lo que devuelva MERGE.
    WITH cambios AS (
        -- Aplica el lote al directorio de clientes y le da a esa tabla el nombre corto c.
        MERGE INTO public.cliente_comercial c
        -- USING comienza la selección de columnas del origen. id es el identificador de la solicitud,
        -- distinto del identificador final del cliente.
        USING (SELECT id, nombre, tipo_persona, tipo_documento, documento, email, telefono, direccion
               -- Toma una sola fila por documento desde la tabla temporal y la llama e.
               FROM pg_temp.integracion_clientes_lote WHERE posicion = 1) e
        -- El cruce empieza comparando el tipo de documento. Un DNI y un RUC se tratan como documentos
        -- distintos.
        ON c.tipo_documento = e.tipo_documento
           -- Recorta espacios exteriores y normaliza a mayúsculas el número del directorio antes de
           -- compararlo con el número de entrada ya normalizado.
           AND upper(btrim(c.numero_documento)) = e.documento
           -- Exige que el documento del directorio tenga contenido. nullif(..., '') convierte un texto
           -- vacío a NULL.
           AND nullif(btrim(c.numero_documento), '') IS NOT NULL
        -- Si la fila coincide, la actualización solo puede avanzar si también coincide el tipo de
        -- persona.
        WHEN MATCHED AND c.tipo_persona = e.tipo_persona
            -- Normaliza el nombre registrado. Recorta los extremos, reemplaza secuencias de espacios por un
            -- espacio y pasa el resultado a minúsculas.
            AND lower(regexp_replace(btrim(c.nombre), '[[:space:]]+', ' ', 'g'))
                -- Compara ese resultado con el nombre de entrada usando la misma normalización. Una discrepancia
                -- real de nombre queda fuera de la actualización automática.
                = lower(regexp_replace(btrim(e.nombre), '[[:space:]]+', ' ', 'g'))
            -- Construye un grupo de valores con los tres datos de contacto actuales.
            AND (c.email, c.telefono, c.direccion)
                -- Compara los contactos, incluso si hay valores vacíos. COALESCE conserva el valor anterior si
                -- falta el nuevo.
                IS DISTINCT FROM (coalesce(e.email,c.email), coalesce(e.telefono,c.telefono), coalesce(e.direccion,c.direccion))
            -- Cuando las condiciones anteriores se cumplen, actualiza correo y teléfono aplicando la misma
            -- regla de conservar valores existentes ante una entrada nula.
            THEN UPDATE SET email = coalesce(e.email,c.email), telefono = coalesce(e.telefono,c.telefono),
                -- Actualiza la dirección con esa misma regla. Esta rama solo modifica campos de contacto.
                direccion = coalesce(e.direccion,c.direccion)
        -- WHEN NOT MATCHED THEN INSERT abre la rama de alta para documentos elegibles que no coinciden
        -- con el directorio.
        WHEN NOT MATCHED THEN INSERT
            -- Enumera las columnas que se guardarán en la ficha nueva.
            (id_cliente, id_local, nombre, tipo_persona, tipo_documento, numero_documento, email, telefono, direccion)
            -- Genera un UUID interno con gen_random_uuid(), usa el local del lote y copia el nombre, tipo de
            -- persona y tipo de documento recibidos.
            VALUES (gen_random_uuid(), local_alta, e.nombre, e.tipo_persona, e.tipo_documento,
                    -- Completa el documento normalizado y los datos de contacto. Las columnas opcionales pueden
                    -- quedar en NULL.
                    e.documento, e.email, e.telefono, e.direccion)
        -- Permite leer la ficha antes y después de la operación con los nombres anterior y posterior.
        RETURNING WITH (OLD AS anterior, NEW AS posterior)
            -- Devuelve el ID de la solicitud, el ID del cliente y la acción efectiva de PostgreSQL, INSERT o
            -- UPDATE.
            e.id, c.id_cliente, merge_action() AS accion,
            -- Para una actualización, inicia un arreglo con los nombres de los campos modificados.
            CASE WHEN merge_action() = 'UPDATE' THEN array_remove(ARRAY[
                -- Agrega email si el valor anterior y el posterior son diferentes.
                CASE WHEN anterior.email IS DISTINCT FROM posterior.email THEN 'email' END,
                -- Agrega telefono bajo la misma condición.
                CASE WHEN anterior.telefono IS DISTINCT FROM posterior.telefono THEN 'telefono' END,
                -- Agrega direccion si su valor cambió.
                CASE WHEN anterior.direccion IS DISTINCT FROM posterior.direccion THEN 'direccion' END
            -- Quita del listado los campos que no cambiaron. Para un alta devuelve una lista vacía.
            ], NULL) ELSE ARRAY[]::text[] END AS campos
    -- Empieza otro resultado intermedio, resueltos, que relaciona cada solicitud con su ficha.
    ), resueltos AS (
        -- Para cada solicitud busca el primer ID de cliente disponible. Puede venir de su propia acción,
        -- de un cliente que ya existía o de la acción de la fila representativa del mismo documento.
        SELECT e.id, coalesce(m.id_cliente, c.id_cliente, principal.id_cliente) AS id_cliente,
               -- Toma los campos modificados de esa solicitud si tuvo acción directa. En los demás casos
               -- utiliza un arreglo vacío.
               coalesce(m.campos, ARRAY[]::text[]) AS campos,
               -- Traduce INSERT a AGREGADO y UPDATE a ACTUALIZADO.
               CASE m.accion WHEN 'INSERT' THEN 'AGREGADO' WHEN 'UPDATE' THEN 'ACTUALIZADO'
                    -- Si una fila elegible quedó vinculada sin una acción propia, se marca como YA_REGISTRADO.
                    ELSE 'YA_REGISTRADO' END AS estado
        -- Lee todas las filas elegibles de la tabla temporal. Aquí también cuentan las filas repetidas
        -- de un documento que no fueron enviadas al MERGE.
        FROM pg_temp.integracion_clientes_lote e
        -- Busca la acción de esta fila. LEFT JOIN conserva la solicitud aunque no haya coincidencia.
        LEFT JOIN cambios m ON m.id = e.id
        -- Busca además la fila representativa de su documento mediante otra referencia a la tabla
        -- temporal.
        LEFT JOIN pg_temp.integracion_clientes_lote primero
               -- Exige el mismo tipo y número de documento y selecciona la fila que recibió posicion = 1.
               ON primero.tipo_documento = e.tipo_documento AND primero.documento = e.documento AND primero.posicion = 1
        -- Une esa fila representativa con la acción que devolvió MERGE, si la hubo.
        LEFT JOIN cambios principal ON principal.id = primero.id
        -- Busca en el directorio una ficha que ya existiera bajo el mismo tipo de documento.
        LEFT JOIN public.cliente_comercial c ON c.tipo_documento = e.tipo_documento
            -- Completa el cruce por número normalizado y descarta documentos vacíos.
            AND upper(btrim(c.numero_documento)) = e.documento AND nullif(btrim(c.numero_documento), '') IS NOT NULL
        -- Conserva la fila si su propia acción o la de su representante devuelve un ID de cliente.
        WHERE coalesce(m.id_cliente, principal.id_cliente) IS NOT NULL
           -- También puede conservarla si ya existía una ficha con el mismo tipo de persona e identidad
           -- compatible.
           OR (c.tipo_persona = e.tipo_persona AND lower(regexp_replace(btrim(c.nombre), '[[:space:]]+', ' ', 'g'))
               -- Termina la comparación de nombres usando espacios y mayúsculas normalizados.
               = lower(regexp_replace(btrim(e.nombre), '[[:space:]]+', ' ', 'g')))
    -- Cierra resueltos y abre la resultado intermedio solicitudes, que actualiza la bandeja.
    ), solicitudes AS (
        -- Selecciona public.integracion_solicitud como tabla destino de esta actualización y usa el
        -- alias s.
        UPDATE public.integracion_solicitud s
        -- Guarda el estado final, vincula el UUID del directorio como texto y limpia el mensaje anterior
        -- del registro resuelto.
        SET estado = r.estado, id_registro = r.id_cliente::text, mensaje = NULL,
            -- Registra la hora de la sentencia y el usuario asociado a la aplicación.
            revisado_en = statement_timestamp(), revisado_por = usuario_revision,
            -- Recupera el arreglo de eventos ya guardado. Si fuera nulo, usa un arreglo vacío y concatena el
            -- evento nuevo con ||.
            eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                -- El evento identifica al usuario, la fecha y la acción aplicar_lote.
                'usuario', usuario_revision, 'fecha', statement_timestamp(), 'accion', 'aplicar_lote',
                -- Completa el evento con el estado y los nombres de los campos modificados.
                'estado', r.estado, 'campos', r.campos))
        -- Usa resueltos como origen de los valores y cruza por el ID de solicitud.
        FROM resueltos r WHERE s.id = r.id
        -- Devuelve el nuevo estado de cada solicitud actualizada para construir los conteos.
        RETURNING s.estado
    -- Cierra la última resultado intermedio.
    )
    -- Abre un objeto JSON con el resultado del lote.
    SELECT jsonb_build_object(
        -- FILTER hace que este contador incluya solo solicitudes con estado AGREGADO.
        'insertados', count(1) FILTER (WHERE estado = 'AGREGADO'),
        -- Cuenta las solicitudes que cambiaron a ACTUALIZADO.
        'actualizados', count(1) FILTER (WHERE estado = 'ACTUALIZADO'),
        -- Cuenta las solicitudes resueltas como YA_REGISTRADO, incluidos duplicados compatibles del
        -- lote.
        'repetidos', count(1) FILTER (WHERE estado = 'YA_REGISTRADO'),
        -- Resta las solicitudes resueltas de las enviadas al procedimiento para calcular las omitidas.
        'omitidos', jsonb_array_length(lote) - count(1))
    -- Asigna el JSON a la variable de salida resultado. Python suma también las filas que había
    -- excluido antes de llamar al procedimiento.
    INTO resultado FROM solicitudes;

    -- Inicia una segunda sentencia SQL para marcar las solicitudes del lote que siguieron
    -- pendientes.
    UPDATE public.integracion_solicitud s
    -- Escribe el motivo de incompatibilidad en el campo de mensaje.
    SET mensaje = 'El lote encontró datos contradictorios para este documento o para la identidad de origen.',
        -- Añade un evento al arreglo de auditoría existente. La operación conserva los eventos
        -- anteriores.
        eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
            -- El evento vincula la exclusión con un usuario, la fecha de la sentencia y la acción
            -- pendiente_validacion.
            'usuario', usuario_revision, 'fecha', statement_timestamp(), 'accion', 'pendiente_validacion',
            -- Mantiene el estado PENDIENTE y guarda un mensaje sobre datos contradictorios.
            'estado', 'PENDIENTE', 'mensaje', 'Datos contradictorios para el documento o la identidad de origen.'))
    -- jsonb_to_recordset(lote) vuelve a leer el arreglo de entrada y aquí extrae solo el ID de cada
    -- solicitud.
    FROM jsonb_to_recordset(lote) AS entrada(id text)
    -- Afecta únicamente solicitudes del lote que todavía tienen estado PENDIENTE.
    WHERE s.id = entrada.id AND s.estado = 'PENDIENTE'
      -- Evita sobrescribir el mismo mensaje y duplicar ese evento cada vez que se intenta ejecutar el
      -- lote con la misma discrepancia.
      AND s.mensaje IS DISTINCT FROM 'El lote encontró datos contradictorios para este documento o para la identidad de origen.';

    -- Elimina la tabla temporal después de usarla. La tabla también está definida como ON COMMIT
    -- DROP.
    DROP TABLE pg_temp.integracion_clientes_lote;
-- END cierra el cuerpo PL/pgSQL del procedimiento.
END
-- El siguiente delimitador cierra la definición del procedimiento.
$$;

-- Quita el permiso general de ejecutar el procedimiento. Más abajo se concede al rol autorizado.
REVOKE EXECUTE ON PROCEDURE public.integracion_merge_clientes(jsonb, integer, integer, jsonb) FROM PUBLIC;
-- El bloque DO se ejecuta al aplicar la migración.
DO $$
-- BEGIN comienza las instrucciones de ese bloque.
BEGIN
    -- Comprueba si existe el rol multi en el catálogo de PostgreSQL.
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'multi') THEN
        -- Si existe, concede a ese rol permiso para llamar al procedimiento con la firma indicada.
        GRANT EXECUTE ON PROCEDURE public.integracion_merge_clientes(jsonb, integer, integer, jsonb) TO multi;
    -- END IF cierra la condición sobre la existencia del rol.
    END IF;
-- END cierra el bloque de instalación.
END
-- El siguiente delimitador termina el bloque DO.
$$;

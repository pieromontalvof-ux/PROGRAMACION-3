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

    WITH cambios AS (
        MERGE INTO public.cliente_comercial c
        USING (SELECT id, nombre, tipo_persona, tipo_documento, documento, email, telefono, direccion
               FROM pg_temp.integracion_clientes_lote WHERE posicion = 1) e
        ON c.tipo_documento = e.tipo_documento
           AND upper(btrim(c.numero_documento)) = e.documento
           AND nullif(btrim(c.numero_documento), '') IS NOT NULL
        WHEN MATCHED AND c.tipo_persona = e.tipo_persona
            AND lower(regexp_replace(btrim(c.nombre), '[[:space:]]+', ' ', 'g'))
                = lower(regexp_replace(btrim(e.nombre), '[[:space:]]+', ' ', 'g'))
            AND (c.email, c.telefono, c.direccion)
                IS DISTINCT FROM (coalesce(e.email,c.email), coalesce(e.telefono,c.telefono), coalesce(e.direccion,c.direccion))
            THEN UPDATE SET email = coalesce(e.email,c.email), telefono = coalesce(e.telefono,c.telefono),
                direccion = coalesce(e.direccion,c.direccion)
        WHEN NOT MATCHED THEN INSERT
            (id_cliente, id_local, nombre, tipo_persona, tipo_documento, numero_documento, email, telefono, direccion)
            VALUES (gen_random_uuid(), local_alta, e.nombre, e.tipo_persona, e.tipo_documento,
                    e.documento, e.email, e.telefono, e.direccion)
        RETURNING WITH (OLD AS anterior, NEW AS posterior)
            e.id, c.id_cliente, merge_action() AS accion,
            CASE WHEN merge_action() = 'UPDATE' THEN array_remove(ARRAY[
                CASE WHEN anterior.email IS DISTINCT FROM posterior.email THEN 'email' END,
                CASE WHEN anterior.telefono IS DISTINCT FROM posterior.telefono THEN 'telefono' END,
                CASE WHEN anterior.direccion IS DISTINCT FROM posterior.direccion THEN 'direccion' END
            ], NULL) ELSE ARRAY[]::text[] END AS campos
    ), resueltos AS (
        SELECT e.id, coalesce(m.id_cliente, c.id_cliente, principal.id_cliente) AS id_cliente,
               coalesce(m.campos, ARRAY[]::text[]) AS campos,
               CASE m.accion WHEN 'INSERT' THEN 'AGREGADO' WHEN 'UPDATE' THEN 'ACTUALIZADO'
                    ELSE 'YA_REGISTRADO' END AS estado
        FROM pg_temp.integracion_clientes_lote e
        LEFT JOIN cambios m ON m.id = e.id
        LEFT JOIN pg_temp.integracion_clientes_lote primero
               ON primero.tipo_documento = e.tipo_documento AND primero.documento = e.documento AND primero.posicion = 1
        LEFT JOIN cambios principal ON principal.id = primero.id
        LEFT JOIN public.cliente_comercial c ON c.tipo_documento = e.tipo_documento
            AND upper(btrim(c.numero_documento)) = e.documento AND nullif(btrim(c.numero_documento), '') IS NOT NULL
        WHERE coalesce(m.id_cliente, principal.id_cliente) IS NOT NULL
           OR (c.tipo_persona = e.tipo_persona AND lower(regexp_replace(btrim(c.nombre), '[[:space:]]+', ' ', 'g'))
               = lower(regexp_replace(btrim(e.nombre), '[[:space:]]+', ' ', 'g')))
    ), solicitudes AS (
        UPDATE public.integracion_solicitud s
        SET estado = r.estado, id_registro = r.id_cliente::text, mensaje = NULL,
            revisado_en = statement_timestamp(), revisado_por = usuario_revision,
            eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                'usuario', usuario_revision, 'fecha', statement_timestamp(), 'accion', 'aplicar_lote',
                'estado', r.estado, 'campos', r.campos))
        FROM resueltos r WHERE s.id = r.id
        RETURNING s.estado
    )
    SELECT jsonb_build_object(
        'insertados', count(1) FILTER (WHERE estado = 'AGREGADO'),
        'actualizados', count(1) FILTER (WHERE estado = 'ACTUALIZADO'),
        'repetidos', count(1) FILTER (WHERE estado = 'YA_REGISTRADO'),
        'omitidos', jsonb_array_length(lote) - count(1))
    INTO resultado FROM solicitudes;

    UPDATE public.integracion_solicitud s
    SET mensaje = 'El lote encontró datos contradictorios para este documento o para la identidad de origen.',
        eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
            'usuario', usuario_revision, 'fecha', statement_timestamp(), 'accion', 'pendiente_validacion',
            'estado', 'PENDIENTE', 'mensaje', 'Datos contradictorios para el documento o la identidad de origen.'))
    FROM jsonb_to_recordset(lote) AS entrada(id text)
    WHERE s.id = entrada.id AND s.estado = 'PENDIENTE'
      AND s.mensaje IS DISTINCT FROM 'El lote encontró datos contradictorios para este documento o para la identidad de origen.';

    DROP TABLE pg_temp.integracion_clientes_lote;
END
$$;

REVOKE EXECUTE ON PROCEDURE public.integracion_merge_clientes(jsonb, integer, integer, jsonb) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'multi') THEN
        GRANT EXECUTE ON PROCEDURE public.integracion_merge_clientes(jsonb, integer, integer, jsonb) TO multi;
    END IF;
END
$$;

ALTER TABLE public.integracion_clave
    DROP CONSTRAINT IF EXISTS integracion_clave_permiso_check;
ALTER TABLE public.integracion_clave
    ADD CONSTRAINT integracion_clave_permiso_check
    CHECK (permiso IN ('clientes', 'proveedores', 'ambos', 'leer_clientes', 'leer_proveedores', 'leer_ambos'));

CREATE TABLE IF NOT EXISTS public.integracion_lectura_cuota (
    id_clave varchar(36) PRIMARY KEY REFERENCES public.integracion_clave(id) ON DELETE CASCADE,
    ventana timestamptz NOT NULL,
    solicitudes integer NOT NULL
);

CREATE OR REPLACE FUNCTION public.integracion_leer_clientes(p_cursor uuid, p_limite integer)
RETURNS TABLE (
    id_cliente uuid, nombre varchar, tipo_persona varchar, tipo_documento varchar,
    numero_documento varchar, email varchar, telefono varchar, direccion varchar
)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT c.id_cliente, c.nombre, c.tipo_persona, c.tipo_documento,
           c.numero_documento, c.email, c.telefono, c.direccion
    FROM public.cliente_comercial c
    WHERE p_cursor IS NULL OR c.id_cliente > p_cursor
    ORDER BY c.id_cliente
    LIMIT p_limite
$$;

REVOKE EXECUTE ON FUNCTION public.integracion_leer_clientes(uuid, integer) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'multi') THEN
        GRANT SELECT, INSERT, UPDATE ON public.integracion_lectura_cuota TO multi;
        GRANT EXECUTE ON FUNCTION public.integracion_leer_clientes(uuid, integer) TO multi;
    END IF;
END
$$;

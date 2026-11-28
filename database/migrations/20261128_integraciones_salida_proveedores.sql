ALTER TABLE public.integracion_clave
    DROP CONSTRAINT IF EXISTS integracion_clave_permiso_check,
    ALTER COLUMN permiso TYPE varchar(24);

ALTER TABLE public.integracion_clave ADD CONSTRAINT integracion_clave_permiso_check
    CHECK (permiso IN ('clientes', 'proveedores', 'ambos', 'leer_clientes', 'leer_proveedores', 'leer_ambos'));

CREATE OR REPLACE FUNCTION public.integracion_leer_proveedores(p_cursor integer, p_limite integer)
RETURNS TABLE (id_proveedor integer, nombre varchar, datos_comerciales jsonb)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT p.id_proveedor, p.nombre, jsonb_strip_nulls(jsonb_build_object(
        'ruc', p.datos_comerciales->>'ruc', 'razon_social', p.datos_comerciales->>'razon_social',
        'nombre_comercial', p.datos_comerciales->>'nombre_comercial',
        'email', p.datos_comerciales->>'email', 'telefono', p.datos_comerciales->>'telefono',
        'direccion', p.datos_comerciales->>'direccion'
    ))
    FROM public.proveedor p
    WHERE p.activo AND (p_cursor IS NULL OR p.id_proveedor > p_cursor)
    ORDER BY p.id_proveedor
    LIMIT p_limite
$$;

REVOKE EXECUTE ON FUNCTION public.integracion_leer_proveedores(integer,integer) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='multi') THEN
        GRANT EXECUTE ON FUNCTION public.integracion_leer_proveedores(integer,integer) TO multi;
    END IF;
END
$$;

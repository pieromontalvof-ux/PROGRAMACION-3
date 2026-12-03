CREATE OR REPLACE FUNCTION public.ia_borrador_guardar(
    p_id uuid, p_usuario integer, p_perfil integer, p_local integer, p_plan jsonb
)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    INSERT INTO public.asistente_ia_borrador(id,id_usuario,id_perfil,id_local,plan)
    VALUES (p_id,p_usuario,p_perfil,p_local,p_plan)
$$;

CREATE OR REPLACE FUNCTION public.ia_borrador_bloquear(
    p_id uuid, p_usuario integer, p_perfil integer, p_local integer
)
RETURNS TABLE (id uuid, id_usuario integer, id_perfil integer, id_local integer, plan jsonb,
    estado varchar, resultado jsonb, creado_en timestamptz, vence_en timestamptz, vigente boolean)
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT b.id,b.id_usuario,b.id_perfil,b.id_local,b.plan,b.estado,b.resultado,b.creado_en,b.vence_en,b.vence_en>now()
    FROM public.asistente_ia_borrador b
    WHERE b.id=p_id AND b.id_usuario=p_usuario AND b.id_perfil=p_perfil AND b.id_local=p_local
    FOR UPDATE
$$;

CREATE OR REPLACE FUNCTION public.ia_borrador_cambiar_estado(p_id uuid, p_estado varchar, p_resultado jsonb)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    UPDATE public.asistente_ia_borrador b
    SET estado=p_estado, resultado=coalesce(p_resultado,b.resultado)
    WHERE b.id=p_id
      AND ((b.estado='PENDIENTE' AND p_estado IN ('CANCELADO','EJECUTANDO'))
           OR (b.estado='EJECUTANDO' AND p_estado IN ('FALLIDO','REALIZADO')))
$$;

REVOKE EXECUTE ON FUNCTION public.ia_borrador_guardar(uuid,integer,integer,integer,jsonb),
    public.ia_borrador_bloquear(uuid,integer,integer,integer),
    public.ia_borrador_cambiar_estado(uuid,varchar,jsonb) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='multi') THEN
        GRANT EXECUTE ON FUNCTION public.ia_borrador_guardar(uuid,integer,integer,integer,jsonb),
            public.ia_borrador_bloquear(uuid,integer,integer,integer),
            public.ia_borrador_cambiar_estado(uuid,varchar,jsonb) TO multi;
    END IF;
END
$$;

CREATE OR REPLACE FUNCTION public.ia_ultima_orden_enviada(p_local integer)
RETURNS date
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT max(o.fecha_registro) FROM public.orden_compra o
    WHERE o.id_local=p_local AND o.estado_orden_compra IN ('ENVIADA','RECEPCIONADA','RECEPCION_PARCIAL','CERRADA_INCOMPLETA')
$$;

REVOKE EXECUTE ON FUNCTION public.ia_ultima_orden_enviada(integer) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='multi') THEN
        GRANT EXECUTE ON FUNCTION public.ia_ultima_orden_enviada(integer) TO multi;
    END IF;
END
$$;

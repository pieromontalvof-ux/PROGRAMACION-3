CREATE OR REPLACE FUNCTION public.ia_cuota_bloquear()
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT pg_advisory_xact_lock(20261124, 17)
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_configuracion()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT to_jsonb(c) FROM public.ia_cuota_config c WHERE c.id=1
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_personal(p_usuario integer)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT to_jsonb(c) FROM public.ia_cuota_usuario c WHERE c.id_usuario=p_usuario
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_consumo(p_usuario integer, p_dia date, p_mes date)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT to_jsonb(filas) FROM (SELECT
          COALESCE(sum(total) FILTER(WHERE dia=p_dia AND id_usuario=p_usuario),0) ud,
          COALESCE(sum(total) FILTER(WHERE id_usuario=p_usuario),0) um,
          COALESCE(sum(total) FILTER(WHERE dia=p_dia),0) gd, COALESCE(sum(total),0) gm
          FROM public.ia_consumo WHERE mes=p_mes) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_reservar(p_id uuid, p_usuario integer, p_perfil integer, p_local integer, p_dia date, p_mes date, p_modelo text, p_monto bigint)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    INSERT INTO public.ia_consumo(id,id_usuario,id_perfil,id_local,dia,mes,modelo,reservado,total,estado)
    VALUES (p_id,p_usuario,p_perfil,p_local,p_dia,p_mes,p_modelo,p_monto,p_monto,'RESERVADO')
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_liquidar(p_id uuid, p_estado text, p_entrada bigint, p_salida bigint, p_total bigint)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    UPDATE public.ia_consumo SET estado=p_estado, entrada=p_entrada, salida=p_salida,
        total=coalesce(p_total,reservado), terminado_en=now()
    WHERE id=p_id AND estado='RESERVADO'
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_habilitar(p_activo boolean, p_admin integer)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    UPDATE public.ia_cuota_config SET consultas_habilitadas=p_activo,actualizado_por=p_admin,actualizado_en=now() WHERE id=1
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_auditar(p_admin integer, p_usuario integer, p_anterior jsonb, p_nuevo jsonb)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    INSERT INTO public.ia_cuota_auditoria(administrador,id_usuario,anterior,nuevo) VALUES(p_admin,p_usuario,p_anterior,p_nuevo)
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_usuarios(p_dia date, p_mes date)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(filas)), '[]'::jsonb) FROM (SELECT u.id_usuario,
          concat_ws(' ',u.nombres,u.apellido_paterno,u.apellido_materno) nombre,
          u.correo_electronico correo, q.id_usuario IS NOT NULL personalizado,
          CASE WHEN q.id_usuario IS NULL THEN c.diario ELSE q.diario END diario,
          CASE WHEN q.id_usuario IS NULL THEN c.mensual ELSE q.mensual END mensual,
          COALESCE(sum(x.total) FILTER(WHERE x.dia=p_dia),0) consumo_diario,
          COALESCE(sum(x.total),0) consumo_mensual,
          COALESCE(sum(x.total) FILTER(WHERE x.estado IN ('RESERVADO','INCIERTO')),0) pendiente
          FROM public.usuario u CROSS JOIN public.ia_cuota_config c
          LEFT JOIN public.ia_cuota_usuario q ON q.id_usuario=u.id_usuario
          LEFT JOIN public.ia_consumo x ON x.id_usuario=u.id_usuario AND x.mes=p_mes
          WHERE c.id=1 GROUP BY u.id_usuario,q.id_usuario,c.id ORDER BY nombre) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_roles()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(filas)), '[]'::jsonb) FROM (SELECT id_perfil AS id,nombre FROM public.perfiles WHERE estado_registro=1 ORDER BY nombre) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_locales()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(filas)), '[]'::jsonb) FROM (SELECT id_local AS id,nombre FROM public.local WHERE estado_registro=1 ORDER BY nombre) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_asignaciones_rol()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(filas)), '[]'::jsonb) FROM (SELECT up.id_usuario,p.id_perfil AS id,p.nombre
          FROM public.usuario_perfiles up JOIN public.perfiles p USING(id_perfil)
          WHERE up.estado_registro=1 AND p.estado_registro=1 ORDER BY p.nombre) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_asignaciones_local()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(filas)), '[]'::jsonb) FROM (SELECT ul.id_usuario,l.id_local AS id,l.nombre
          FROM public.usuario_local ul JOIN public.local l USING(id_local)
          WHERE ul.estado_registro=1 AND l.estado_registro=1 ORDER BY l.nombre) AS filas
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_usuario_existe(p_usuario integer)
RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT FROM public.usuario WHERE id_usuario=p_usuario)
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_guardar_personal(p_usuario integer, p_diario bigint, p_mensual bigint, p_admin integer)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    INSERT INTO public.ia_cuota_usuario(id_usuario,diario,mensual,actualizado_por) VALUES (p_usuario,p_diario,p_mensual,p_admin)
    ON CONFLICT(id_usuario) DO UPDATE SET diario=excluded.diario,mensual=excluded.mensual,
        actualizado_por=p_admin,actualizado_en=now()
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_guardar_global(p_diario bigint, p_mensual bigint, p_global_diario bigint, p_global_mensual bigint, p_activo boolean, p_admin integer)
RETURNS void
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    INSERT INTO public.ia_cuota_config(id,diario,mensual,global_diario,global_mensual,activo,actualizado_por)
    VALUES (1,p_diario,p_mensual,p_global_diario,p_global_mensual,p_activo,p_admin)
    ON CONFLICT(id) DO UPDATE SET diario=excluded.diario,mensual=excluded.mensual,global_diario=excluded.global_diario,
        global_mensual=excluded.global_mensual,activo=excluded.activo,actualizado_por=p_admin,actualizado_en=now()
$$;

CREATE OR REPLACE FUNCTION public.ia_cuota_heredar(p_usuario integer)
RETURNS jsonb
LANGUAGE sql VOLATILE SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $$
    WITH anterior AS (DELETE FROM public.ia_cuota_usuario WHERE id_usuario=p_usuario RETURNING diario,mensual) SELECT to_jsonb(anterior) FROM anterior
$$;

REVOKE EXECUTE ON FUNCTION public.ia_cuota_bloquear(),
    public.ia_cuota_configuracion(),
    public.ia_cuota_personal(integer),
    public.ia_cuota_consumo(integer,date,date),
    public.ia_cuota_reservar(uuid,integer,integer,integer,date,date,text,bigint),
    public.ia_cuota_liquidar(uuid,text,bigint,bigint,bigint),
    public.ia_cuota_habilitar(boolean,integer),
    public.ia_cuota_auditar(integer,integer,jsonb,jsonb),
    public.ia_cuota_usuarios(date,date),
    public.ia_cuota_roles(),
    public.ia_cuota_locales(),
    public.ia_cuota_asignaciones_rol(),
    public.ia_cuota_asignaciones_local(),
    public.ia_cuota_usuario_existe(integer),
    public.ia_cuota_guardar_personal(integer,bigint,bigint,integer),
    public.ia_cuota_guardar_global(bigint,bigint,bigint,bigint,boolean,integer),
    public.ia_cuota_heredar(integer) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='multi') THEN
        GRANT EXECUTE ON FUNCTION public.ia_cuota_bloquear(),
    public.ia_cuota_configuracion(),
    public.ia_cuota_personal(integer),
    public.ia_cuota_consumo(integer,date,date),
    public.ia_cuota_reservar(uuid,integer,integer,integer,date,date,text,bigint),
    public.ia_cuota_liquidar(uuid,text,bigint,bigint,bigint),
    public.ia_cuota_habilitar(boolean,integer),
    public.ia_cuota_auditar(integer,integer,jsonb,jsonb),
    public.ia_cuota_usuarios(date,date),
    public.ia_cuota_roles(),
    public.ia_cuota_locales(),
    public.ia_cuota_asignaciones_rol(),
    public.ia_cuota_asignaciones_local(),
    public.ia_cuota_usuario_existe(integer),
    public.ia_cuota_guardar_personal(integer,bigint,bigint,integer),
    public.ia_cuota_guardar_global(bigint,bigint,bigint,bigint,boolean,integer),
    public.ia_cuota_heredar(integer) TO multi;
    END IF;
END
$$;

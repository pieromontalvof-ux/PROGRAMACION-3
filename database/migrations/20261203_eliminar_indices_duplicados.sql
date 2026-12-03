DO $$
DECLARE
    par record;
    anterior regclass;
    vigente regclass;
BEGIN
    FOR par IN SELECT * FROM (VALUES
        ('ix_factura_orden', 'ix_factura_recepcion_orden'),
        ('ix_upl_usuario_activo', 'ix_usuario_puestos_activos'),
        ('ux_inventario_cierre_detalle_producto', 'uq_inventario_detalle')
    ) AS indices(duplicado, conservado)
    LOOP
        anterior := to_regclass('public.' || quote_ident(par.duplicado));
        vigente := to_regclass('public.' || quote_ident(par.conservado));

        IF EXISTS (
            SELECT 1
            FROM pg_index AS duplicado
            JOIN pg_index AS conservado ON conservado.indexrelid = vigente
            WHERE duplicado.indexrelid = anterior
              AND conservado.indisvalid AND conservado.indisready
              AND NOT duplicado.indisreplident AND NOT duplicado.indisclustered
              AND duplicado.indisunique = conservado.indisunique
              AND substring(pg_get_indexdef(anterior) from '^CREATE (?:UNIQUE )?INDEX [^ ]+ (ON .*)')
                  = substring(pg_get_indexdef(vigente) from '^CREATE (?:UNIQUE )?INDEX [^ ]+ (ON .*)')
              AND NOT EXISTS (
                  SELECT 1 FROM pg_constraint WHERE conindid = anterior
              )
        ) THEN
            EXECUTE 'DROP INDEX public.' || quote_ident(par.duplicado);
        END IF;
    END LOOP;
END;
$$;

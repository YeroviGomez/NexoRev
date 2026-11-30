from collections import Counter, defaultdict

from django.db import migrations


def _pair_key(nombre, unidad):
    nombre = (nombre or '').strip()
    if not nombre:
        return None
    return nombre.casefold(), (unidad or '').strip().casefold()


def _most_common(values):
    return min(
        values,
        key=lambda value: (-values[value], value.casefold(), value),
    )


def forwards(apps, schema_editor):
    alias = schema_editor.connection.alias
    Metrica = apps.get_model('princpal', 'Metrica')
    MedicionClinica = apps.get_model('princpal', 'MedicionClinica')
    ObjetivoTerapeutico = apps.get_model('princpal', 'ObjetivoTerapeutico')
    EvaluacionClinica = apps.get_model('princpal', 'EvaluacionClinica')

    metrica_eva, _ = Metrica.objects.using(alias).update_or_create(
        es_eva=True,
        defaults={
            'nombre': 'Dolor (EVA)',
            'unidad': '/10',
            'direccion_mejora': 'BAJA',
            'valor_min': 0,
            'valor_max': 10,
            'creado_por_id': None,
        },
    )

    groups = defaultdict(lambda: {
        'names': Counter(),
        'units': Counter(),
        'directions': set(),
    })
    objectives = list(
        ObjetivoTerapeutico.objects.using(alias).order_by('pk')
    )
    evaluations = list(
        EvaluacionClinica.objects.using(alias).order_by('pk')
    )

    for objective in objectives:
        key = _pair_key(objective.metrica, objective.unidad)
        if key is None:
            print(
                f'Objetivo {objective.pk} no tiene métrica legacy; '
                'corrige el dato antes de migrar.'
            )
            raise RuntimeError(
                f'No se puede asociar el objetivo {objective.pk} a una métrica.'
            )
        group = groups[key]
        group['names'][objective.metrica.strip()] += 1
        group['units'][(objective.unidad or '').strip()] += 1
        direction = 'BAJA' if objective.direccion == 'menor' else 'SUBE'
        if objective.direccion not in ('mayor', 'menor'):
            print(
                f'Objetivo {objective.pk}: dirección inválida '
                f'{objective.direccion!r}; se usará SUBE para la métrica.'
            )
        group['directions'].add(direction)

    for evaluation in evaluations:
        key = _pair_key(evaluation.metrica, evaluation.unidad)
        if key is None:
            continue
        group = groups[key]
        group['names'][evaluation.metrica.strip()] += 1
        group['units'][(evaluation.unidad or '').strip()] += 1

    name_group_counts = Counter(key[0] for key in groups)
    used_names = {
        nombre.casefold()
        for nombre in Metrica.objects.using(alias).values_list('nombre', flat=True)
    }
    metric_ids_by_pair = {}
    created_count = 0
    conflicts = []
    eva_like = []

    for key in sorted(groups):
        group = groups[key]
        base_name = _most_common(group['names'])
        unit = _most_common(group['units'])
        directions = sorted(group['directions']) or ['SUBE']
        direction_conflict = len(directions) > 1
        needs_unit = name_group_counts[key[0]] > 1

        if direction_conflict:
            conflicts.append((base_name, unit, directions))
            print(
                f'Métrica heredada {base_name!r} ({unit!r}) tiene '
                f'direcciones opuestas: {", ".join(directions)}.'
            )
        if 'eva' in base_name.casefold() or 'dolor' in base_name.casefold():
            eva_like.append(base_name)
            print(
                f'Métrica heredada {base_name!r} parece relacionada con EVA; '
                'se conservará separada de Dolor (EVA).'
            )

        metric_ids = []
        for direction in directions:
            details = []
            if needs_unit or direction_conflict:
                if unit:
                    details.append(unit)
                if direction_conflict:
                    details.append(direction)
            candidate = (
                f'{base_name} ({", ".join(details)})'
                if details else base_name
            )
            if candidate.casefold() in used_names:
                fallback_details = [part for part in (unit, direction) if part]
                candidate = f'{base_name} ({", ".join(fallback_details)})'
            suffix = 2
            original_candidate = candidate
            while candidate.casefold() in used_names:
                candidate = f'{original_candidate} {suffix}'
                suffix += 1
            if len(candidate) > 150:
                print(
                    f'Nombre de métrica demasiado largo ({len(candidate)}/150): '
                    f'{candidate!r}; no se truncará.'
                )
                raise RuntimeError(
                    'Resuelve los nombres de métricas heredadas que exceden '
                    '150 caracteres antes de volver a ejecutar esta migración.'
                )

            metrica, created = Metrica.objects.using(alias).get_or_create(
                nombre=candidate,
                defaults={
                    'unidad': unit,
                    'direccion_mejora': direction,
                    'es_eva': False,
                    'creado_por_id': None,
                },
            )
            if created:
                created_count += 1
            used_names.add(metrica.nombre.casefold())
            metric_ids.append((direction, metrica.pk))
        metric_ids_by_pair[key] = metric_ids

    for objective in objectives:
        key = _pair_key(objective.metrica, objective.unidad)
        direction = 'BAJA' if objective.direccion == 'menor' else 'SUBE'
        matching = dict(metric_ids_by_pair[key])
        objective.metrica_catalogo_id = matching.get(
            direction,
            next(iter(matching.values())),
        )
        objective.save(update_fields=['metrica_catalogo'])

    measurement_count = 0
    for evaluation in evaluations:
        key = _pair_key(evaluation.metrica, evaluation.unidad)
        if key is not None and evaluation.valor_actual is not None:
            for _, metric_id in metric_ids_by_pair[key]:
                _, created = MedicionClinica.objects.using(alias).update_or_create(
                    evaluacion_id=evaluation.pk,
                    metrica_id=metric_id,
                    defaults={'valor': evaluation.valor_actual},
                )
                measurement_count += int(created)
        _, created = MedicionClinica.objects.using(alias).update_or_create(
            evaluacion_id=evaluation.pk,
            metrica_id=metrica_eva.pk,
            defaults={'valor': evaluation.nivel_dolor},
        )
        measurement_count += int(created)

    print(
        'Migración de métricas completada: '
        f'{created_count} métricas heredadas, '
        f'{len(objectives)} objetivos asociados y '
        f'{measurement_count} mediciones creadas.'
    )
    if not conflicts:
        print('No se encontraron direcciones contradictorias.')
    if not eva_like:
        print('No se encontraron nombres heredados que parezcan EVA.')


def backwards(apps, schema_editor):
    alias = schema_editor.connection.alias
    MedicionClinica = apps.get_model('princpal', 'MedicionClinica')
    ObjetivoTerapeutico = apps.get_model('princpal', 'ObjetivoTerapeutico')
    EvaluacionClinica = apps.get_model('princpal', 'EvaluacionClinica')

    restored_objectives = 0
    for objective in ObjetivoTerapeutico.objects.using(alias).select_related(
        'metrica_catalogo',
    ).iterator():
        metrica = objective.metrica_catalogo
        if not metrica:
            continue
        if len(metrica.nombre) > 100:
            print(
                f'Reversión: no se puede restaurar en el campo legacy de 100 '
                f'caracteres la métrica {metrica.nombre!r} del objetivo {objective.pk}.'
            )
            continue
        objective.metrica = metrica.nombre
        objective.unidad = metrica.unidad
        objective.save(update_fields=['metrica', 'unidad'])
        restored_objectives += 1

    restored_evaluations = 0
    lost_measurements = 0
    for evaluation in EvaluacionClinica.objects.using(alias).order_by('pk').iterator():
        measurements = list(
            MedicionClinica.objects.using(alias).filter(
                evaluacion_id=evaluation.pk,
                metrica__es_eva=False,
            ).select_related('metrica').order_by('metrica_id', 'pk')
        )
        if not measurements:
            continue
        chosen = measurements[0]
        if len(chosen.metrica.nombre) > 100:
            print(
                f'Reversión: no se puede restaurar en el campo legacy de 100 '
                f'caracteres la métrica {chosen.metrica.nombre!r} de la evaluación '
                f'{evaluation.pk}.'
            )
            continue
        evaluation.metrica = chosen.metrica.nombre
        evaluation.valor_actual = chosen.valor
        evaluation.unidad = chosen.metrica.unidad
        evaluation.save(update_fields=['metrica', 'valor_actual', 'unidad'])
        restored_evaluations += 1
        lost_measurements += len(measurements) - 1

    print(
        'Reversión legacy: '
        f'{restored_objectives} objetivos y {restored_evaluations} evaluaciones '
        'restaurados; '
        f'{lost_measurements} mediciones adicionales no son representables '
        'en el esquema anterior.'
    )


class Migration(migrations.Migration):

    dependencies = [
        ('princpal', '0020_clinical_metric_catalog_and_measurements'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]

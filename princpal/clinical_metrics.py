from .models import MedicionClinica, ObjetivoTerapeutico


def load_measurements_for_evaluations(evaluations):
    evaluation_ids = [evaluation.pk for evaluation in evaluations]
    if not evaluation_ids:
        return []
    return list(
        MedicionClinica.objects.filter(
            evaluacion_id__in=evaluation_ids,
        ).select_related(
            'evaluacion',
            'metrica',
        ).order_by(
            'evaluacion__fecha',
            'evaluacion_id',
            'metrica__nombre',
            'pk',
        )
    )


def measurements_by_evaluation(measurements):
    payloads = {}
    for measurement in measurements:
        payloads.setdefault(measurement.evaluacion_id, []).append({
            'metricId': measurement.metrica_id,
            'name': measurement.metrica.nombre,
            'value': float(measurement.valor),
            'unit': measurement.metrica.unidad,
            'isEva': measurement.metrica.es_eva,
        })
    return payloads


def goal_completion_states(goals, measurements=None, through=None):
    goals = list(goals)
    if not goals:
        return {}

    if measurements is None:
        patient_ids = {goal.paciente_id for goal in goals}
        metric_ids = {
            goal.metrica_catalogo_id
            for goal in goals
            if goal.metrica_catalogo_id is not None
        }
        measurement_query = MedicionClinica.objects.filter(
            evaluacion__paciente_id__in=patient_ids,
            metrica_id__in=metric_ids,
        ).select_related('evaluacion', 'metrica')
        if through is not None:
            measurement_query = measurement_query.filter(
                evaluacion__fecha__lte=through,
            )
        measurements = measurement_query.order_by(
            'evaluacion__fecha',
            'evaluacion_id',
        )

    latest_by_patient_metric = {}
    ordered_measurements = sorted(
        measurements,
        key=lambda measurement: (
            measurement.evaluacion.fecha,
            measurement.evaluacion_id,
        ),
    )
    for measurement in ordered_measurements:
        if through is not None and measurement.evaluacion.fecha > through:
            continue
        key = (measurement.evaluacion.paciente_id, measurement.metrica_id)
        latest_by_patient_metric[key] = measurement

    states = {}
    for goal in goals:
        current = None
        if goal.metrica_catalogo_id is not None:
            current = latest_by_patient_metric.get(
                (goal.paciente_id, goal.metrica_catalogo_id),
            )
        completed = bool(current and (
            current.valor <= goal.valor_objetivo
            if goal.direccion == ObjetivoTerapeutico.DIRECCION_MENOR
            else current.valor >= goal.valor_objetivo
        ))
        states[goal.pk] = {
            'completed': completed,
            'measurement': current,
        }
    return states

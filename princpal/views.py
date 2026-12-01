from django.contrib import messages
from django.contrib.auth.hashers import is_password_usable
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.conf import settings
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.urls import reverse
from functools import wraps
from pathlib import Path
from datetime import date, timedelta
from zoneinfo import available_timezones
import random
import re
import mimetypes
import logging
import os
import json
import shutil
import subprocess
import unicodedata
from urllib.parse import parse_qs, urlparse
from .forms import (
    AssignRoutineForm,
    BODY_ZONE_FILTER_OPTIONS,
    DiagnosticoForm,
    EvaluacionClinicaForm,
    FotoPerfilForm,
    MedicionClinicaFormSet,
    MetricaForm,
    ObjetivoTerapeuticoForm,
    ProfileUpdateForm,
    RescheduleSessionForm,
    SaveRoutineTemplateForm,
    ScheduleSessionForm,
    VideoUploadForm,
)
from .models import (
    Diagnostico,
    EjercicioPlantillaRutina,
    EjercicioRutinaAsignada,
    EvaluacionClinica,
    Metrica,
    OcurrenciaRutina,
    ObjetivoTerapeutico,
    Paciente,
    PlantillaRutina,
    RegistroGestionSesion,
    RutinaAsignada,
    Sesion,
    SolicitudReagendamiento,
    SolicitudModificacionDiagnostico,
    Video,
    VideoView,
)
from .clinical_metrics import (
    goal_completion_states,
    load_measurements_for_evaluations,
    measurements_by_evaluation,
)

from crear_cuenta.models import SECURITY_QUESTION_CHOICES, SecurityQuestion, Usuario
from notificaciones.models import ConfiguracionPostura, HistorialConfiguracionPostura
from notificaciones.services import crear_alerta_dolor, enviar_correo_alerta

VIDEO_PAGE_SIZE = 8

logger = logging.getLogger(__name__)


def request_prefers_json(request):
    return (
        'application/json' in request.headers.get('Accept', '')
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )


def patient_invitation_pending(paciente):
    usuario = paciente.usuario
    return bool(
        usuario
        and usuario.role == Usuario.ROLE_PACIENTE
        and usuario.is_active
        and not is_password_usable(usuario.password)
    )


def get_page_number(value):
    try:
        return max(int(value), 1)
    except (TypeError, ValueError):
        return 1


def build_video_history_page(queryset, videos_by_id, date_field, page_number, user_email):
    page_number = get_page_number(page_number)
    total = queryset.count()
    page_count = max((total + VIDEO_PAGE_SIZE - 1) // VIDEO_PAGE_SIZE, 1)
    page_number = min(page_number, page_count)
    start = (page_number - 1) * VIDEO_PAGE_SIZE
    items = []
    page_items = list(queryset[start:start + VIDEO_PAGE_SIZE])
    video_ids = [item['video_id'] for item in page_items]
    latest_views = VideoView.objects.filter(
        user_email=user_email,
        video_id__in=video_ids,
    )
    if date_field == 'completed_at':
        latest_views = latest_views.filter(completed=True, completed_at__isnull=False).order_by(
            '-completed_at', '-pk',
        )
    else:
        latest_views = latest_views.order_by('-viewed_at', '-pk')
    posture_status_by_video = {}
    for view in latest_views:
        posture_status_by_video.setdefault(view.video_id, (
            'activa' if view.posture_review_enabled is True
            else 'inactiva' if view.posture_review_enabled is False
            else 'sin_registro'
        ))

    for item in page_items:
        video_index, video = videos_by_id[item['video_id']]
        items.append({
            'title': video['title'],
            'video_id': item['video_id'],
            'preview_image': video.get('preview_image', ''),
            date_field: item['last_activity'],
            'catalog_index': video_index,
            'posture_review_status': posture_status_by_video.get(item['video_id'], 'sin_registro'),
        })

    return {
        'items': items,
        'count': total,
        'page': page_number,
        'has_previous': page_number > 1,
        'has_next': start + VIDEO_PAGE_SIZE < total,
    }


def load_external_videos():
    catalog_path = Path(__file__).resolve().parent / 'data' / 'videos.txt'
    videos = []
    if not catalog_path.exists():
        return videos

    lines = [line.strip() for line in catalog_path.read_text(encoding='utf-8').splitlines()]
    blocks = []
    current_block = []
    for line in lines:
        if line.startswith('##') and current_block:
            blocks.append(current_block)
            current_block = []
        if line and (line.startswith('##') or not line.startswith('#')):
            current_block.append(line)
    if current_block:
        blocks.append(current_block)

    for block in blocks:
        if block[0].startswith('##'):
            if len(block) < 5:
                continue
            title = re.sub(r'^##\s*', '', block[0]).strip()
            description, level, category, video_url = [value.strip() for value in block[1:5]]
        else:
            video_url = block[0]
            title = 'Video de rehabilitación'
            description = 'Video agregado desde el catálogo de enlaces.'
            level = 'Recomendado'
            category = 'General'

        video_id = get_youtube_video_id(video_url)
        if not video_id:
            continue

        difficulty = {
            'principiante': 'easy',
            'bajo': 'easy',
            'intermedio': 'medium',
            'medio': 'medium',
            'avanzado': 'hard',
            'alto': 'hard',
        }.get(level.lower(), 'easy')
        videos.append({
            'catalog_index': len(videos),
            'title': title,
            'description': description,
            'duration': '',
            'difficulty': difficulty,
            'level': level,
            'category': category,
            'url': normalize_youtube_url(video_url),
            'embed_url': f'https://www.youtube.com/embed/{video_id}?rel=0',
            'video_id': video_id,
            'preview_image': f'https://img.youtube.com/vi/{video_id}/hqdefault.jpg' if video_id else '',
        })
    return videos


def load_videos():
    videos = load_external_videos()
    videos.extend({
        'title': video.title,
        'description': video.description or 'Video local de rehabilitación.',
        'duration': '',
        'difficulty': {'principiante': 'easy', 'intermedio': 'medium', 'avanzado': 'hard'}.get(video.level.lower(), 'easy'),
        'level': video.level,
        'category': video.category,
        'url': video.file.url,
        'video_url': video.file.url,
        'hls_url': f'{settings.MEDIA_URL}{video.hls_manifest}' if video.hls_manifest else '',
        'quality_sources': json.dumps({
            0: video.file.url,
            360: f'{settings.MEDIA_URL}hls/{video.pk}/quality_360.mp4',
            480: f'{settings.MEDIA_URL}hls/{video.pk}/quality_480.mp4',
            720: f'{settings.MEDIA_URL}hls/{video.pk}/quality_720.mp4',
        }),
        'embed_url': '',
        'video_id': f'local-{video.pk}',
        'preview_image': video.thumbnail.url if video.thumbnail else '',
        'is_local': True,
    } for video in Video.objects.all())
    for index, video in enumerate(videos):
        video['catalog_index'] = index
    return videos


def normalize_video_text(value):
    normalized = unicodedata.normalize('NFKD', value or '')
    return ''.join(character for character in normalized if not unicodedata.combining(character)).casefold()


BODY_ZONE_VIDEO_TERMS = {
    'cabeza': ('cabeza', 'cabezas', 'head'),
    'cuello': ('cuello', 'cervical', 'neck'),
    'espalda superior': ('espalda superior', 'dorsal', 'upper back'),
    'espalda inferior': ('espalda inferior', 'lumbar', 'lower back'),
    'pecho': ('pecho', 'pectoral', 'torax', 'chest'),
    'abdomen y pelvis': ('abdomen', 'abdominal', 'pelvis', 'cadera', 'hip', 'core'),
    'hombro': ('hombro', 'hombros', 'shoulder'),
    'brazo': (
        'brazo', 'brazos', 'biceps', 'triceps', 'arm', 'arms',
        'codo', 'codos', 'elbow', 'antebrazo', 'antebrazos', 'forearm',
    ),
    'mano': ('mano', 'manos', 'muneca', 'munecas', 'dedo', 'dedos', 'wrist', 'hand'),
    'muslo': ('muslo', 'muslos', 'cuadriceps', 'isquiotibiales', 'thigh'),
    'rodilla': ('rodilla', 'rodillas', 'knee'),
    'pierna inferior': (
        'pierna', 'piernas', 'pantorrilla', 'pantorrillas', 'gemelo', 'gemelos',
        'shin', 'calf', 'tobillo', 'tobillos', 'ankle',
    ),
    'pie': ('pie', 'pies', 'foot', 'feet'),
}

def recommended_videos_for_zone(videos, zone):
    normalized_zone = normalize_video_text(zone)
    if not normalized_zone:
        return []

    matching_regions = [
        region for region in BODY_ZONE_VIDEO_TERMS
        if region in normalized_zone
    ]
    if not matching_regions and any(
        region in normalized_zone for region in ('codo', 'antebrazo')
    ):
        matching_regions.append('brazo')
    if not matching_regions and 'cadera' in normalized_zone:
        matching_regions.append('abdomen y pelvis')
    if not matching_regions and 'tobillo' in normalized_zone:
        matching_regions.append('pierna inferior')
    if not matching_regions and 'espalda' in normalized_zone:
        matching_regions.extend(('espalda superior', 'espalda inferior'))
    region = max(matching_regions, key=len) if matching_regions else ''
    if not region:
        return []

    selected_zone_keys = {region.replace(' ', '-')}
    recommendations = []
    seen_video_ids = set()
    for video in videos:
        if video['video_id'] in seen_video_ids:
            continue
        if selected_zone_keys.intersection(video_zone_filter_keys(video)):
            recommendations.append(video)
            seen_video_ids.add(video['video_id'])
    return recommendations


def video_zone_filter_keys(video):
    searchable_text = normalize_video_text(' '.join((
        video.get('category', ''),
        video.get('title', ''),
        video.get('description', ''),
    )))
    keys = []
    for region, terms in BODY_ZONE_VIDEO_TERMS.items():
        if any(
            re.search(rf'(?<![a-z]){re.escape(term)}(?![a-z])', searchable_text)
            for term in terms
        ):
            keys.append(region.replace(' ', '-'))
    has_generic_back = any(
        re.search(rf'(?<![a-z]){term}(?![a-z])', searchable_text)
        for term in ('espalda', 'back')
    )
    has_specific_back = any(
        re.search(rf'(?<![a-z]){term}(?![a-z])', searchable_text)
        for term in (
            'espalda superior', 'espalda inferior',
            'dorsal', 'lumbar', 'upper back', 'lower back',
        )
    )
    if has_generic_back and not has_specific_back:
        keys.extend(('espalda-superior', 'espalda-inferior'))
    return keys


def add_video_zone_filter_keys(videos):
    return [
        {**video, 'body_zone_filter_keys': video_zone_filter_keys(video)}
        for video in videos
    ]


def prioritize_recommended_videos(videos, zone):
    recommendations = recommended_videos_for_zone(videos, zone)
    recommended_ids = {video['video_id'] for video in recommendations}
    ordered_videos = [
        {**video, 'is_recommended': video['video_id'] in recommended_ids}
        for video in videos
    ]
    ordered_videos.sort(key=lambda video: not video['is_recommended'])
    return ordered_videos, recommendations


def patient_recommendation_zone(email):
    usuario = Usuario.objects.filter(email=email, is_active=True, role=Usuario.ROLE_PACIENTE).first()
    if not usuario:
        return ''
    diagnostico = Diagnostico.objects.filter(usuario=usuario).first()
    if diagnostico and diagnostico.zona_afectada:
        return diagnostico.zona_afectada
    paciente = Paciente.objects.filter(usuario=usuario).first()
    return paciente.zona_afectada if paciente else ''


def recent_video_history(videos, email, page_number=1):
    videos_by_id = {
        video['video_id']: (index, video)
        for index, video in enumerate(videos)
    }
    recent_views = VideoView.objects.filter(
        user_email=email,
        video_id__in=videos_by_id,
    ).values('video_id').annotate(
        last_activity=Max('viewed_at'),
    ).order_by('-last_activity', 'video_id')

    return build_video_history_page(
        recent_views,
        videos_by_id,
        'viewed_at',
        page_number,
        email,
    )


def completed_video_history(videos_by_id, email, page_number=1, paciente=None):
    completed_views = VideoView.objects.filter(
        user_email=email,
        completed=True,
        completed_at__isnull=False,
        video_id__in=videos_by_id,
    ).values('video_id').annotate(
        last_activity=Max('completed_at'),
    ).order_by('-last_activity', 'video_id')
    video_items = list(completed_views)
    completed_occurrences = []
    routine_video_ids = set()
    if paciente:
        completed_occurrences = list(
            OcurrenciaRutina.objects.filter(
                asignacion__paciente=paciente,
                completada_en__isnull=False,
            ).select_related('asignacion').prefetch_related(
                'asignacion__ejercicios',
            ).order_by('-completada_en', '-pk')
        )

    items = []
    for occurrence in completed_occurrences:
        assignment = occurrence.asignacion
        occurrence_video_ids = {assignment.video_id}
        occurrence_video_ids.update(
            exercise.video_id for exercise in assignment.ejercicios.all()
        )
        routine_video_ids.update(occurrence_video_ids)
        display_video_id = next(
            (
                video_id for video_id in [assignment.video_id, *sorted(occurrence_video_ids)]
                if video_id in videos_by_id
            ),
            None,
        )
        video_index, video = videos_by_id.get(display_video_id, (None, None))
        items.append({
            'kind': 'routine_occurrence',
            'title': assignment.titulo,
            'video_id': display_video_id,
            'preview_image': video.get('preview_image', '') if video else '',
            'completed_at': occurrence.completada_en,
            'catalog_index': video_index,
            'posture_review_status': 'sin_registro',
            'pain': occurrence.nivel_dolor,
            'difficulty': occurrence.get_dificultad_display(),
            'comment': occurrence.comentario,
        })

    video_ids = [item['video_id'] for item in video_items if item['video_id'] not in routine_video_ids]
    latest_views = VideoView.objects.filter(
        user_email=email,
        video_id__in=video_ids,
        completed=True,
        completed_at__isnull=False,
    ).order_by('-completed_at', '-pk')
    posture_status_by_video = {}
    for view in latest_views:
        posture_status_by_video.setdefault(view.video_id, (
            'activa' if view.posture_review_enabled is True
            else 'inactiva' if view.posture_review_enabled is False
            else 'sin_registro'
        ))
    for item in video_items:
        video_id = item['video_id']
        if video_id in routine_video_ids:
            continue
        video_index, video = videos_by_id[video_id]
        items.append({
            'kind': 'video',
            'title': video['title'],
            'video_id': video_id,
            'preview_image': video.get('preview_image', ''),
            'completed_at': item['last_activity'],
            'catalog_index': video_index,
            'posture_review_status': posture_status_by_video.get(video_id, 'sin_registro'),
        })

    items.sort(
        key=lambda item: (item['completed_at'], item['title'].casefold()),
        reverse=True,
    )
    page_number = get_page_number(page_number)
    total = len(items)
    page_count = max((total + VIDEO_PAGE_SIZE - 1) // VIDEO_PAGE_SIZE, 1)
    page_number = min(page_number, page_count)
    start = (page_number - 1) * VIDEO_PAGE_SIZE
    return {
        'items': items[start:start + VIDEO_PAGE_SIZE],
        'count': total,
        'page': page_number,
        'has_previous': page_number > 1,
        'has_next': start + VIDEO_PAGE_SIZE < total,
    }


def normalize_youtube_url(url):
    """Devuelve una URL HTTPS de YouTube a partir de sus formatos habituales."""
    video_id = get_youtube_video_id(url)
    return f'https://www.youtube.com/watch?v={video_id}' if video_id else ''


def get_youtube_video_id(url):
    """Extrae y valida el ID desde youtube.com, youtu.be, shorts o embed."""
    value = (url or '').strip()
    if value.startswith('://'):
        value = f'https{value}'
    elif not value.startswith(('http://', 'https://')):
        value = f'https://{value}'

    parsed_url = urlparse(value)
    hostname = parsed_url.netloc.lower().split(':', 1)[0]
    if hostname not in {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be', 'www.youtu.be'}:
        return ''

    if hostname.endswith('youtu.be'):
        candidate = parsed_url.path.strip('/').split('/', 1)[0]
    elif parsed_url.path.startswith('/watch'):
        candidate = parse_qs(parsed_url.query).get('v', [''])[0]
    elif parsed_url.path.startswith(('/shorts/', '/embed/', '/live/')):
        candidate = parsed_url.path.split('/')[2]
    else:
        candidate = ''

    return candidate if re.fullmatch(r'[A-Za-z0-9_-]{6,}', candidate) else ''


def require_login(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not request.session.get('current_user'):
            return redirect('login')
        return view_func(request, *args, **kwargs)
    return _wrapped_view


@require_GET
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
def session_status_api(request):
    if not request.session.get('current_user'):
        return JsonResponse(
            {'authenticated': False, 'error': 'Tu sesión terminó. Inicia sesión nuevamente.'},
            status=401,
        )
    return JsonResponse({'authenticated': True})


def doctor_dashboard_data(doctor):
    patients = list(
        Paciente.objects.filter(doctor=doctor).select_related('usuario').order_by('nombre', 'pk')
    )
    patient_ids = [patient.pk for patient in patients]
    user_ids = [patient.usuario_id for patient in patients if patient.usuario_id]
    evaluations = list(EvaluacionClinica.objects.filter(
        paciente_id__in=patient_ids,
    ).order_by('fecha', 'pk'))
    measurements = load_measurements_for_evaluations(evaluations)
    measurement_payloads = measurements_by_evaluation(measurements)
    evaluations_by_patient = {patient_id: [] for patient_id in patient_ids}
    for evaluation in evaluations:
        evaluation_measurements = measurement_payloads.get(evaluation.pk, [])
        primary_measurement = next(
            (measurement for measurement in evaluation_measurements if not measurement['isEva']),
            None,
        )
        evaluations_by_patient[evaluation.paciente_id].append({
            'date': timezone.localtime(evaluation.fecha).isoformat(),
            'pain': evaluation.nivel_dolor,
            'metric': primary_measurement['name'] if primary_measurement else '',
            'value': primary_measurement['value'] if primary_measurement else None,
            'unit': primary_measurement['unit'] if primary_measurement else '',
            'measurements': evaluation_measurements,
        })

    goals = list(
        ObjetivoTerapeutico.objects.filter(
            paciente_id__in=patient_ids,
        ).select_related('metrica_catalogo')
    )
    goal_states = goal_completion_states(goals, measurements=measurements)
    goals_by_patient = {patient_id: [] for patient_id in patient_ids}
    for goal in goals:
        metrica = goal.metrica_catalogo
        goals_by_patient[goal.paciente_id].append({
            'id': goal.pk,
            'name': goal.nombre,
            'metricId': goal.metrica_catalogo_id,
            'metric': metrica.nombre if metrica else '',
            'direction': goal.direccion,
            'target': float(goal.valor_objetivo),
            'unit': metrica.unidad if metrica else '',
            'completedGlobal': goal_states[goal.pk]['completed'],
            'createdAt': timezone.localtime(goal.creado_en).isoformat(),
        })

    sessions_by_patient = {patient_id: [] for patient_id in patient_ids}
    for session in Sesion.objects.filter(
        paciente_id__in=patient_ids,
        estado__in=(
            Sesion.ESTADO_PROGRAMADA,
            Sesion.ESTADO_COMPLETADA,
            Sesion.ESTADO_NO_ASISTIO,
        ),
    ).order_by('fecha', 'pk'):
        event_date = session.realizada_en or session.fecha
        sessions_by_patient[session.paciente_id].append({
            'id': session.pk,
            'date': timezone.localtime(event_date).isoformat(),
            'scheduledDate': timezone.localtime(session.fecha).isoformat(),
            'objective': session.objetivo,
            'status': session.estado,
            'completed': session.estado == Sesion.ESTADO_COMPLETADA,
        })

    routine_feedback_by_patient = {patient_id: [] for patient_id in patient_ids}
    for occurrence in OcurrenciaRutina.objects.filter(
        asignacion__paciente_id__in=patient_ids,
        completada_en__isnull=False,
    ).select_related('asignacion', 'asignacion__paciente').order_by('-completada_en', '-pk'):
        routine_feedback_by_patient[occurrence.asignacion.paciente_id].append({
            'routine': occurrence.asignacion.titulo,
            'date': timezone.localtime(occurrence.completada_en).date().isoformat(),
            'dateDisplay': timezone.localtime(occurrence.completada_en).strftime('%d/%m/%Y'),
            'pain': occurrence.nivel_dolor,
            'difficulty': occurrence.get_dificultad_display(),
            'comment': occurrence.comentario,
        })

    diagnoses_by_user = {
        diagnosis.usuario_id: diagnosis
        for diagnosis in Diagnostico.objects.filter(usuario_id__in=user_ids)
    }
    data = []
    for patient in patients:
        diagnosis = diagnoses_by_user.get(patient.usuario_id)
        data.append({
            'id': patient.pk,
            'name': patient.nombre,
            'age': patient.edad,
            'affectedZone': patient.zona_afectada,
            'progress': patient.avance,
            'progressHistory': patient.historial_avance or [{
                'fecha': timezone.localtime(patient.fecha_registro).isoformat(),
                'avance': patient.avance,
            }],
            'state': patient.estado,
            'stateDisplay': patient.get_estado_display(),
            'stateColor': patient.color_estado,
            'invitationPending': patient_invitation_pending(patient),
            'diagnosisPain': diagnosis.nivel_dolor if diagnosis else None,
            'diagnosisDate': timezone.localtime(diagnosis.fecha).isoformat() if diagnosis else None,
            'evaluations': evaluations_by_patient[patient.pk],
            'goals': goals_by_patient[patient.pk],
            'sessions': sessions_by_patient[patient.pk],
            'routineFeedback': routine_feedback_by_patient[patient.pk],
        })
    return data


def doctor_home_summary(doctor):
    sessions = Sesion.objects.filter(paciente__doctor=doctor)
    today = timezone.localdate()
    return {
        'today_sessions': sessions.filter(
            fecha__date=today,
            estado__in=(
                Sesion.ESTADO_PROGRAMADA,
                Sesion.ESTADO_COMPLETADA,
                Sesion.ESTADO_NO_ASISTIO,
            ),
        ).count(),
        'pending_tickets': SolicitudReagendamiento.objects.filter(
            sesion__paciente__doctor=doctor,
            estado=SolicitudReagendamiento.ESTADO_PENDIENTE,
        ).count(),
        'open_sessions': sessions.filter(estado=Sesion.ESTADO_PROGRAMADA).count(),
    }


def diagnostic_modification_request_payloads(doctor):
    requests = SolicitudModificacionDiagnostico.objects.filter(
        paciente__doctor=doctor,
    ).select_related('paciente', 'solicitante', 'revisada_por', 'diagnostico').order_by('-creada_en', '-pk')
    return [
        {
            'id': item.pk,
            'patient_id': item.paciente_id,
            'patient': item.paciente.nombre,
            'diagnosis_zone': item.diagnostico.zona_afectada,
            'diagnosis_pain': item.diagnostico.nivel_dolor,
            'status': item.estado,
            'status_display': item.get_estado_display(),
            'reason': item.motivo,
            'response': item.respuesta_medico,
            'created_at': timezone.localtime(item.creada_en).strftime('%d/%m/%Y %H:%M'),
        }
        for item in requests
    ]


def patient_diagnostic_modification_payload(paciente):
    if not paciente:
        return None
    diagnostico = Diagnostico.objects.filter(usuario=paciente.usuario).first()
    if not diagnostico:
        return None
    solicitud = SolicitudModificacionDiagnostico.objects.filter(
        diagnostico=diagnostico,
        solicitante=paciente.usuario,
    ).order_by('-creada_en', '-pk').first()
    if not solicitud:
        return {'status': 'sin_solicitud', 'status_display': 'Sin solicitud', 'response': ''}
    return {
        'id': solicitud.pk,
        'status': solicitud.estado,
        'status_display': solicitud.get_estado_display(),
        'reason': solicitud.motivo,
        'response': solicitud.respuesta_medico,
    }


def posture_configuration_history_payload(doctor, videos):
    video_titles = {video['video_id']: video['title'] for video in videos}
    configurations = HistorialConfiguracionPostura.objects.filter(
        doctor=doctor,
    ).order_by('-registrada_en', '-pk')
    return [
        {
            'video_id': item.video_id,
            'title': video_titles.get(item.video_id, item.video_id),
            'status': item.estado,
            'status_display': item.get_estado_display(),
            'configured_at': timezone.localtime(item.registrada_en).strftime('%d/%m/%Y %H:%M'),
            'joint': dict(ConfiguracionPostura.ARTICULACION_CHOICES).get(item.articulacion, '—'),
            'side': dict(ConfiguracionPostura.LADO_CHOICES).get(item.lado, '—'),
        }
        for item in configurations
    ]


def session_management_history_payload(doctor):
    records = RegistroGestionSesion.objects.filter(
        doctor=doctor,
    ).select_related('paciente', 'realizado_por').order_by('-registrada_en', '-pk')
    session_states = dict(Sesion.ESTADO_CHOICES)
    return [
        {
            'patient': item.paciente.nombre,
            'objective': item.objetivo,
            'action': item.get_accion_display(),
            'actor': item.realizado_por.nombre if item.realizado_por else 'Usuario',
            'recorded_at': timezone.localtime(item.registrada_en).strftime('%d/%m/%Y %H:%M'),
            'old_date': (
                timezone.localtime(item.fecha_anterior).strftime('%d/%m/%Y %H:%M')
                if item.fecha_anterior else ''
            ),
            'new_date': (
                timezone.localtime(item.fecha_nueva).strftime('%d/%m/%Y %H:%M')
                if item.fecha_nueva else ''
            ),
            'old_state': session_states.get(item.estado_anterior, item.estado_anterior),
            'new_state': session_states.get(item.estado_nuevo, item.estado_nuevo),
        }
        for item in records
    ]


def reschedule_request_payloads(doctor):
    requests = SolicitudReagendamiento.objects.filter(
        sesion__paciente__doctor=doctor,
        estado=SolicitudReagendamiento.ESTADO_PENDIENTE,
    ).select_related('sesion', 'sesion__paciente').order_by('creada_en', 'pk')
    return [
        {
            'id': item.pk,
            'patient_id': item.sesion.paciente_id,
            'patient': item.sesion.paciente.nombre,
            'session': item.sesion.objetivo,
            'current_date': timezone.localtime(item.sesion.fecha).strftime('%d/%m/%Y %H:%M'),
            'original_date': timezone.localtime(item.fecha_original).strftime('%d/%m/%Y %H:%M'),
            'requested_date': timezone.localtime(item.fecha_propuesta).strftime('%d/%m/%Y %H:%M'),
            'alternative_date': (
                timezone.localtime(item.fecha_alternativa).strftime('%d/%m/%Y %H:%M')
                if item.fecha_alternativa else ''
            ),
            'reason': item.motivo,
            'response': item.respuesta_medico,
        }
        for item in requests
    ]


def patient_reschedule_request_payloads(paciente):
    requests = SolicitudReagendamiento.objects.filter(
        sesion__paciente=paciente,
    ).select_related('sesion').order_by('-creada_en', '-pk')
    return [
        {
            'id': item.pk,
            'session': item.sesion.objetivo,
            'status': item.estado,
            'status_display': item.get_estado_display(),
            'original_date': timezone.localtime(item.fecha_original).strftime('%d/%m/%Y %H:%M'),
            'current_date': timezone.localtime(item.sesion.fecha).strftime('%d/%m/%Y %H:%M'),
            'requested_date': timezone.localtime(item.fecha_propuesta).strftime('%d/%m/%Y %H:%M'),
            'alternative_date': (
                timezone.localtime(item.fecha_alternativa).strftime('%d/%m/%Y %H:%M')
                if item.fecha_alternativa else ''
            ),
            'reason': item.motivo,
            'response': item.respuesta_medico,
        }
        for item in requests
    ]


def routine_template_payloads(doctor):
    templates = list(
        PlantillaRutina.objects.filter(doctor=doctor)
        .prefetch_related('ejercicios')
        .order_by('nombre', 'pk')
    )
    template_data = {}
    for template in templates:
        template_data[str(template.pk)] = {
            'name': template.nombre,
            'description': template.descripcion,
            'active': template.activa,
            'exercises': [
                {
                    'id': exercise.pk,
                    'video_id': exercise.video_id,
                    'title': exercise.titulo,
                    'order': exercise.orden,
                }
                for exercise in template.ejercicios.all()
            ],
        }
    return templates, template_data


def patient_progress_payload(paciente, videos=None):
    evaluations = list(paciente.evaluaciones.order_by('fecha', 'pk'))
    measurements = load_measurements_for_evaluations(evaluations)
    objectives = list(paciente.objetivos.select_related('metrica_catalogo').all())
    objective_states = goal_completion_states(
        objectives,
        measurements=measurements,
    )
    goals = []
    for goal in objectives:
        goals.append({
            'name': goal.nombre,
            'completed': objective_states[goal.pk]['completed'],
        })

    sessions = list(Sesion.objects.filter(
        paciente=paciente,
        estado__in=(
            Sesion.ESTADO_PROGRAMADA,
            Sesion.ESTADO_COMPLETADA,
            Sesion.ESTADO_NO_ASISTIO,
        ),
    ))
    due_sessions = [
        session for session in sessions
        if session.fecha <= timezone.now()
    ]
    completed_sessions = sum(
        session.estado == Sesion.ESTADO_COMPLETADA
        for session in due_sessions
    )
    today = timezone.localdate()
    routine_assignments = list(
        RutinaAsignada.objects.filter(paciente=paciente)
        .prefetch_related('ejercicios', 'ocurrencias')
    )
    occurrences = list(
        OcurrenciaRutina.objects.filter(asignacion__paciente=paciente)
        .select_related('asignacion')
        .prefetch_related('asignacion__ejercicios')
        .order_by('fecha', 'pk')
    )
    assignments_with_occurrences = {occurrence.asignacion_id for occurrence in occurrences}
    video_indexes = {
        video['video_id']: index
        for index, video in enumerate(videos or [])
    }

    def exercise_payload(exercise):
        video_index = video_indexes.get(exercise.video_id)
        return {
            'title': exercise.titulo,
            'series': exercise.series,
            'repetitions': exercise.repeticiones,
            'duration': exercise.duracion_minutos,
            'notes': exercise.notas_medico,
            'videoUrl': reverse('video_detail', args=[video_index]) if video_index is not None else '',
        }

    routine_items = [{
        'id': occurrence.pk,
        'title': occurrence.asignacion.titulo,
        'date': occurrence.fecha.isoformat(),
        'completed': occurrence.completada_en is not None,
        'pain': occurrence.nivel_dolor,
        'difficulty': occurrence.get_dificultad_display(),
        'comment': occurrence.comentario,
        'exercises': [
            exercise_payload(exercise)
            for exercise in occurrence.asignacion.ejercicios.all()
        ],
    } for occurrence in occurrences]
    for assignment in routine_assignments:
        if assignment.pk in assignments_with_occurrences:
            continue
        routine_items.append({
            'id': None,
            'title': assignment.titulo,
            'date': assignment.fecha_programada.isoformat(),
            'completed': assignment.completada_en is not None,
            'pain': None,
            'difficulty': '',
            'comment': '',
            'exercises': [
                exercise_payload(exercise)
                for exercise in assignment.ejercicios.all()
            ],
        })
    routine_items.sort(key=lambda item: (item['date'], item['title']))
    todays_routines = [routine for routine in routine_items if routine['date'] == today.isoformat()]
    due_routines = [routine for routine in routine_items if date.fromisoformat(routine['date']) <= today]
    completed_today = sum(routine['completed'] for routine in todays_routines)
    activity_days = sorted({
        timezone.localtime(occurrence.completada_en).date()
        for occurrence in occurrences if occurrence.completada_en
    } | {
        timezone.localtime(assignment.completada_en).date()
        for assignment in routine_assignments
        if assignment.completada_en and assignment.pk not in assignments_with_occurrences
    }, reverse=True)
    streak = 0
    expected_day = today
    if activity_days and activity_days[0] == today - timedelta(days=1):
        expected_day = activity_days[0]
    for activity_day in activity_days:
        if activity_day != expected_day:
            break
        streak += 1
        expected_day -= timedelta(days=1)

    favorable_evaluations = sum(
        current.nivel_dolor < previous.nivel_dolor
        for previous, current in zip(evaluations, evaluations[1:])
    )
    evaluation_comparisons = max(len(evaluations) - 1, 0)
    goal_percent = round(sum(goal['completed'] for goal in goals) * 100 / len(goals)) if goals else 0
    session_percent = round(completed_sessions * 100 / len(due_sessions)) if due_sessions else 0
    completed_due_routines = sum(routine['completed'] for routine in due_routines)
    routine_percent = round(completed_due_routines * 100 / len(due_routines)) if due_routines else 0
    evaluation_percent = round(favorable_evaluations * 100 / evaluation_comparisons) if evaluation_comparisons else 0
    recovery_percent = round((goal_percent + session_percent + routine_percent + evaluation_percent) / 4)

    last_session = max(
        (
            session.realizada_en or session.fecha
            for session in sessions
            if session.estado == Sesion.ESTADO_COMPLETADA
        ),
        default=None,
    )
    progress_history = paciente.historial_avance or [{
        'fecha': timezone.localtime(paciente.fecha_registro).isoformat(),
        'avance': paciente.avance,
    }]
    pending_routines = [routine for routine in routine_items if not routine['completed']]
    return {
        'recoveryPercent': recovery_percent,
        'stage': paciente.estado,
        'stageLabel': paciente.get_estado_display(),
        'progressHistory': progress_history,
        'goals': goals,
        'goalCompleted': sum(goal['completed'] for goal in goals),
        'goalTotal': len(goals),
        'sessionsCompleted': completed_sessions,
        'sessionsPlanned': len(due_sessions),
        'routinesCompleted': completed_due_routines,
        'routinesAssigned': len(due_routines),
        'routinesPending': len(due_routines) - completed_due_routines,
        'streak': streak,
        'lastSession': timezone.localtime(last_session).isoformat() if last_session else None,
        'dailyRoutinesAssigned': len(todays_routines),
        'dailyRoutinesCompleted': completed_today,
        'dailyPercent': round(completed_today * 100 / len(todays_routines)) if todays_routines else 0,
        'dailyHasAssignments': bool(todays_routines),
        'dailyPendingAssignments': sum(not routine['completed'] for routine in todays_routines),
        'evaluationFavorable': favorable_evaluations,
        'evaluationTotal': evaluation_comparisons,
        'routines': pending_routines,
        'components': {
            'goals': goal_percent,
            'sessions': session_percent,
            'routines': routine_percent,
            'evaluations': evaluation_percent,
        },
    }


def refresh_patient_progress(paciente):
    progress = patient_progress_payload(paciente)['recoveryPercent']
    if paciente.avance != progress:
        paciente.registrar_avance(progress)


@require_login
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
def patient_progress_data_api(request):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_PACIENTE,
    ).first()
    paciente = Paciente.objects.filter(usuario=usuario).first() if usuario else None
    if not paciente:
        return JsonResponse({'success': False, 'error': 'No se encontró el progreso de este paciente.'}, status=404)
    refresh_patient_progress(paciente)
    return JsonResponse({'success': True, 'progress': patient_progress_payload(paciente, load_videos())})


@require_login
@require_POST
def save_routine_template(request):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_DOCTOR,
    ).first()
    if not doctor:
        return HttpResponseForbidden('Solo el médico puede gestionar plantillas de rutina.')

    template_id = request.POST.get('plantilla_id', '').strip()
    template = None
    if template_id:
        if not template_id.isdecimal():
            messages.error(request, 'La plantilla seleccionada no es válida.')
            return redirect('/principal/#rutinas')
        template = get_object_or_404(PlantillaRutina, pk=int(template_id), doctor=doctor)

    form = SaveRoutineTemplateForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Revisa el nombre y la descripción de la plantilla.')
        return redirect('/principal/#rutinas')

    video_catalog = load_videos()
    videos_by_id = {video['video_id']: (index, video) for index, video in enumerate(video_catalog)}
    selected_ids = request.POST.getlist('video_ids')
    if not selected_ids:
        messages.error(request, 'Selecciona al menos un video para la plantilla.')
        return redirect('/principal/#rutinas')
    if len(selected_ids) != len(set(selected_ids)) or any(video_id not in videos_by_id for video_id in selected_ids):
        messages.error(request, 'La selección de videos no es válida.')
        return redirect('/principal/#rutinas')

    ordered_videos = []
    seen_orders = set()
    for video_id in selected_ids:
        catalog_index, video = videos_by_id[video_id]
        order_text = request.POST.get(f'orden_{catalog_index}', '').strip()
        if not order_text.isdecimal() or int(order_text) < 1 or int(order_text) in seen_orders:
            messages.error(request, 'Define un orden único y válido para cada video seleccionado.')
            return redirect('/principal/#rutinas')
        order = int(order_text)
        seen_orders.add(order)
        ordered_videos.append((order, video))
    ordered_videos.sort(key=lambda item: item[0])

    with transaction.atomic():
        if template is None:
            template = PlantillaRutina.objects.create(
                doctor=doctor,
                nombre=form.cleaned_data['nombre'].strip(),
                descripcion=form.cleaned_data['descripcion'].strip(),
            )
        else:
            template.nombre = form.cleaned_data['nombre'].strip()
            template.descripcion = form.cleaned_data['descripcion'].strip()
            template.save(update_fields=['nombre', 'descripcion', 'actualizada_en'])
            template.ejercicios.all().delete()
        EjercicioPlantillaRutina.objects.bulk_create([
            EjercicioPlantillaRutina(
                plantilla=template,
                video_id=video['video_id'],
                titulo=video['title'][:150],
                orden=order,
            )
            for order, video in ordered_videos
        ])
    messages.success(request, f'Plantilla «{template.nombre}» guardada.')
    return redirect('/principal/#rutinas')


@require_login
@require_POST
def manage_routine_template(request, plantilla_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_DOCTOR,
    ).first()
    if not doctor:
        return HttpResponseForbidden('Solo el médico puede gestionar plantillas de rutina.')
    template = get_object_or_404(PlantillaRutina, pk=plantilla_id, doctor=doctor)
    action = request.POST.get('action')
    if action == 'delete':
        if template.asignaciones.exists():
            messages.error(request, 'Esta plantilla ya tiene asignaciones y no se puede eliminar; puedes desactivarla.')
        else:
            template.delete()
            messages.success(request, 'Plantilla eliminada.')
    elif action == 'deactivate':
        template.activa = False
        template.save(update_fields=['activa', 'actualizada_en'])
        messages.success(request, 'Plantilla desactivada.')
    elif action == 'activate':
        template.activa = True
        template.save(update_fields=['activa', 'actualizada_en'])
        messages.success(request, 'Plantilla activada.')
    else:
        messages.error(request, 'La acción solicitada no es válida.')
    return redirect('/principal/#rutinas')


@require_login
@require_POST
def assign_routine_view(request, paciente_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_DOCTOR,
    ).first()
    if not doctor:
        return JsonResponse({'success': False, 'error': 'Solo el médico puede asignar rutinas.'}, status=403)
    paciente = get_object_or_404(Paciente, pk=paciente_id, doctor=doctor)
    template_id = request.POST.get('plantilla', '').strip()
    template = None
    if template_id.isdecimal():
        template = get_object_or_404(PlantillaRutina, pk=int(template_id), doctor=doctor)
        if not template.activa:
            return JsonResponse({'success': False, 'error': 'La plantilla está desactivada y no se puede asignar.'}, status=400)
        if not template.ejercicios.exists():
            return JsonResponse({'success': False, 'error': 'La plantilla no tiene ejercicios y no se puede asignar.'}, status=400)

    plantillas = PlantillaRutina.objects.filter(doctor=doctor, activa=True)
    ejercicios = list(template.ejercicios.all()) if template else []
    form = AssignRoutineForm(
        request.POST,
        plantillas=plantillas,
        ejercicios=ejercicios,
    )
    if not form.is_valid():
        error = next(
            (message for messages_list in form.errors.values() for message in messages_list),
            'Revisa los datos de la asignación.',
        )
        return JsonResponse({'success': False, 'error': error}, status=400)

    if template is None or form.cleaned_data['plantilla'].pk != template.pk:
        return JsonResponse({'success': False, 'error': 'Selecciona una plantilla activa y válida.'}, status=400)
    if form.cleaned_data['fecha_inicio'] < timezone.localdate():
        return JsonResponse({'success': False, 'error': 'La fecha de inicio no puede ser anterior a hoy.'}, status=400)

    start_date = form.cleaned_data['fecha_inicio']
    end_date = form.cleaned_data['fecha_fin']
    weekdays = form.cleaned_data['dias_semana']
    occurrence_dates = []
    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() in weekdays:
            occurrence_dates.append(current_date)
        current_date += timedelta(days=1)
    if not occurrence_dates:
        return JsonResponse({'success': False, 'error': 'No hay sesiones en el intervalo con los días seleccionados.'}, status=400)

    exercises = list(template.ejercicios.all())
    with transaction.atomic():
        assignment = RutinaAsignada.objects.create(
            paciente=paciente,
            video_id=exercises[0].video_id,
            titulo=template.nombre,
            fecha_programada=occurrence_dates[0],
            plantilla=template,
            fecha_inicio=start_date,
            fecha_fin=end_date,
            dias_semana=weekdays,
        )
        EjercicioRutinaAsignada.objects.bulk_create([
            EjercicioRutinaAsignada(
                asignacion=assignment,
                video_id=exercise.video_id,
                titulo=exercise.titulo,
                orden=exercise.orden,
                series=form.cleaned_data[f'ejercicio_{exercise.pk}_series'],
                repeticiones=form.cleaned_data[f'ejercicio_{exercise.pk}_repeticiones'].strip(),
                duracion_minutos=form.cleaned_data[f'ejercicio_{exercise.pk}_duracion'],
                notas_medico=form.cleaned_data[f'ejercicio_{exercise.pk}_notas'].strip(),
            )
            for exercise in exercises
        ])
        OcurrenciaRutina.objects.bulk_create([
            OcurrenciaRutina(asignacion=assignment, fecha=occurrence_date)
            for occurrence_date in occurrence_dates
        ])
    refresh_patient_progress(paciente)
    weekday_labels = ['L', 'M', 'X', 'J', 'V', 'S', 'D']
    selected_days = '-'.join(weekday_labels[day] for day in weekdays)
    message = (
        f'Rutina asignada a {paciente.nombre}: {selected_days} hasta '
        f'{end_date.strftime("%d/%m/%Y")} ({len(occurrence_dates)} sesiones).'
    )
    logger.info(
        'routine_assigned doctor_id=%s patient_id=%s template_id=%s occurrences=%s',
        doctor.pk,
        paciente.pk,
        template.pk,
        len(occurrence_dates),
    )
    return JsonResponse({'success': True, 'message': message})


@require_login
@require_POST
def complete_routine_occurrence(request, ocurrencia_id):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_PACIENTE,
    ).first()
    paciente = Paciente.objects.filter(usuario=usuario).first() if usuario else None
    if not paciente:
        return JsonResponse({'success': False, 'error': 'No se encontró tu perfil de paciente.'}, status=404)
    occurrence = get_object_or_404(
        OcurrenciaRutina.objects.select_related('asignacion'),
        pk=ocurrencia_id,
        asignacion__paciente=paciente,
    )
    if occurrence.completada_en:
        return JsonResponse({'success': False, 'error': 'Esta rutina ya está marcada como completada.'}, status=400)

    pain_text = request.POST.get('nivel_dolor', '').strip()
    difficulty = request.POST.get('dificultad', '').strip()
    comment = request.POST.get('comentario', '').strip()
    if not pain_text.isdecimal() or not 0 <= int(pain_text) <= 10:
        return JsonResponse({'success': False, 'error': 'El dolor debe estar entre 0 y 10.'}, status=400)
    if difficulty not in dict(OcurrenciaRutina.DIFICULTAD_CHOICES):
        return JsonResponse({'success': False, 'error': 'Selecciona una dificultad válida.'}, status=400)

    with transaction.atomic():
        occurrence = get_object_or_404(
            OcurrenciaRutina.objects.select_for_update(of=('self',)).select_related('asignacion'),
            pk=ocurrencia_id,
            asignacion__paciente=paciente,
        )
        if occurrence.completada_en:
            return JsonResponse(
                {'success': False, 'error': 'Esta rutina ya está marcada como completada.'},
                status=400,
            )

        occurrence.nivel_dolor = int(pain_text)
        occurrence.dificultad = difficulty
        occurrence.comentario = comment
        occurrence.completada_en = timezone.now()
        occurrence.save(update_fields=['nivel_dolor', 'dificultad', 'comentario', 'completada_en'])
        refresh_patient_progress(paciente)
        alerta = None
        try:
            with transaction.atomic():
                alerta = crear_alerta_dolor(occurrence)
        except Exception:
            logger.exception('No se pudo crear alerta de dolor para la ocurrencia %s.', occurrence.pk)
        if alerta:
            transaction.on_commit(lambda: enviar_correo_alerta(alerta))

    return JsonResponse({
        'success': True,
        'message': 'Rutina marcada como completada.',
        'completed_at': timezone.localtime(occurrence.completada_en).isoformat(),
    })


@require_login
def media_file_view(request, path):
    media_root = Path(settings.MEDIA_ROOT).resolve()
    file_path = (media_root / path).resolve()
    if media_root not in file_path.parents or not file_path.is_file():
        raise Http404

    file_size = file_path.stat().st_size
    content_type = mimetypes.guess_type(file_path.name)[0] or 'application/octet-stream'
    range_header = request.headers.get('Range', '')
    if not range_header.startswith('bytes='):
        response = StreamingHttpResponse(_stream_file(file_path, 0, file_size), content_type=content_type)
        response['Content-Length'] = str(file_size)
        response['Accept-Ranges'] = 'bytes'
        return response

    try:
        start_text, end_text = range_header[6:].split('-', 1)
        start = int(start_text) if start_text else max(file_size - int(end_text), 0)
        end = int(end_text) if end_text else file_size - 1
        if start < 0 or start > end or end >= file_size:
            raise ValueError
    except (TypeError, ValueError):
        response = StreamingHttpResponse(status=416)
        response['Content-Range'] = f'bytes */{file_size}'
        return response

    content_length = end - start + 1
    response = StreamingHttpResponse(_stream_file(file_path, start, content_length), status=206, content_type=content_type)
    response['Content-Length'] = str(content_length)
    response['Content-Range'] = f'bytes {start}-{end}/{file_size}'
    response['Accept-Ranges'] = 'bytes'
    return response


def _stream_file(file_path, start, length):
    with file_path.open('rb') as video_file:
        video_file.seek(start)
        remaining = length
        while remaining:
            chunk = video_file.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def generate_hls(video):
    """Genera tres calidades HLS; devuelve la ruta relativa del manifiesto."""
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg and os.name == 'nt':
        winget_root = Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft' / 'WinGet' / 'Packages'
        matches = list(winget_root.glob('Gyan.FFmpeg.Shared_*/*/bin/ffmpeg.exe'))
        ffmpeg = str(matches[0]) if matches else ''
    if not ffmpeg or not video.file:
        return ''

    output_dir = Path(settings.MEDIA_ROOT) / 'hls' / str(video.pk)
    output_dir.mkdir(parents=True, exist_ok=True)
    for quality in ('360p', '480p', '720p'):
        (output_dir / quality).mkdir(exist_ok=True)

    source_path = str(Path(video.file.path))
    has_audio = subprocess.run(
        [ffmpeg, '-i', source_path],
        capture_output=True, text=True,
    ).stderr.find('Audio:') >= 0
    for height in (360, 480, 720):
        quality_command = [
            ffmpeg, '-y', '-i', source_path,
            '-vf', f'scale=-2:{height}', '-c:v', 'libx264', '-preset', 'veryfast',
            '-profile:v', 'main', '-pix_fmt', 'yuv420p', '-b:v',
            {360: '800k', 480: '1500k', 720: '3000k'}[height],
        ]
        if has_audio:
            quality_command += ['-c:a', 'aac', '-profile:a', 'aac_low', '-ar', '44100', '-ac', '2', '-b:a', '128k']
        else:
            quality_command += ['-an']
        quality_command += ['-movflags', '+faststart', str(output_dir / f'quality_{height}.mp4')]
        try:
            subprocess.run(quality_command, check=True, capture_output=True, text=True)
        except (OSError, subprocess.CalledProcessError):
            for generated_height in (360, 480, 720):
                (output_dir / f'quality_{generated_height}.mp4').unlink(missing_ok=True)
            break

    output_pattern = str(output_dir / '%v' / 'segment_%03d.ts').replace('\\', '/')
    playlist_pattern = str(output_dir / '%v' / 'playlist.m3u8').replace('\\', '/')
    command = [
        ffmpeg, '-y', '-i', str(Path(video.file.path)),
        '-filter_complex',
        '[0:v]split=3[v360][v480][v720];'
        '[v360]scale=-2:360[v360out];'
        '[v480]scale=-2:480[v480out];'
        '[v720]scale=-2:720[v720out]',
        '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'main',
        '-b:v:0', '800k', '-maxrate:v:0', '856k', '-bufsize:v:0', '1200k',
        '-b:v:1', '1500k', '-maxrate:v:1', '1605k', '-bufsize:v:1', '2250k',
        '-b:v:2', '3000k', '-maxrate:v:2', '3210k', '-bufsize:v:2', '4500k',
        '-f', 'hls', '-hls_time', '6', '-hls_playlist_type', 'vod',
        '-hls_segment_filename', output_pattern,
        '-master_pl_name', 'master.m3u8',
        playlist_pattern,
    ]
    video_maps = [
        '-map', '[v360out]', '-map', '[v480out]', '-map', '[v720out]',
    ]
    if has_audio:
        video_maps = [
            '-map', '[v360out]', '-map', '0:a:0',
            '-map', '[v480out]', '-map', '0:a:0',
            '-map', '[v720out]', '-map', '0:a:0',
        ]
        audio_options = ['-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', '128k', '-ar', '44100', '-ac', '2', '-var_stream_map', 'v:0,a:0 v:1,a:1 v:2,a:2']
    else:
        audio_options = ['-var_stream_map', 'v:0 v:1 v:2']
    command[command.index('-c:v'):command.index('-f')] = video_maps + [
        '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'main',
        '-b:v:0', '800k', '-maxrate:v:0', '856k', '-bufsize:v:0', '1200k',
        '-b:v:1', '1500k', '-maxrate:v:1', '1605k', '-bufsize:v:1', '2250k',
        '-b:v:2', '3000k', '-maxrate:v:2', '3210k', '-bufsize:v:2', '4500k',
    ] + audio_options
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        for playlist in (output_dir / 'master.m3u8',):
            playlist.unlink(missing_ok=True)
        for quality_dir in ('0', '1', '2', '360p', '480p', '720p'):
            shutil.rmtree(output_dir / quality_dir, ignore_errors=True)
        return ''
    return f'hls/{video.pk}/master.m3u8'


@require_login
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
@ensure_csrf_cookie
def principal_view(request):
    show_security_tips = request.session.pop('show_security_tips', False)
    show_initial_guide = request.session.pop('show_initial_guide', False)
    show_diagnostic_saved = request.session.pop('show_diagnostic_saved', False)
    current_user_email = request.session.get('current_user', '')
    usuario = Usuario.objects.filter(email=current_user_email, is_active=True).first()
    if not usuario:
        return redirect('login')

    paciente = None
    doctor_patients = []
    available_patients = []
    patient_progress_series = []
    calendar_sessions = []
    request.session.pop('diagnostico_id', None)
    diagnostico = Diagnostico.objects.filter(usuario=usuario).first() if usuario.is_paciente else None
    active_view = 'inicio'
    paciente = Paciente.objects.filter(usuario=usuario).select_related('doctor').first()
    if usuario.is_paciente and paciente is None:
        from crear_cuenta.services import enlazar_paciente_con_usuario

        try:
            paciente = enlazar_paciente_con_usuario(usuario)
        except ValidationError as error:
            return HttpResponse(error.messages[0], status=409)

    diagnostic_initial = {
        'zona_afectada': (
            diagnostico.zona_afectada if diagnostico and diagnostico.zona_afectada
            else paciente.zona_afectada if paciente else ''
        ),
    }
    form = DiagnosticoForm(
        request.POST or None,
        instance=diagnostico,
        initial=diagnostic_initial,
    )
    active_diagnostic_request = None
    if usuario.is_paciente and diagnostico:
        active_diagnostic_request = SolicitudModificacionDiagnostico.objects.filter(
            diagnostico=diagnostico,
            solicitante=usuario,
            estado=SolicitudModificacionDiagnostico.ESTADO_APROBADA,
        ).order_by('-actualizada_en', '-pk').first()

    if request.method == "POST":
        if not usuario.is_paciente:
            return HttpResponseForbidden('Solo los pacientes pueden enviar este formulario.')

        if request.POST.get('action') == 'delete_diagnostico':
            messages.error(request, 'Las respuestas del diagnóstico no pueden eliminarse. Solicita una modificación al profesional.')
            return redirect('/principal/#diagnostico')

        if diagnostico and not active_diagnostic_request:
            messages.error(request, 'El diagnóstico ya está registrado. Debes solicitar una modificación y esperar la aprobación del profesional.')
            return redirect('/principal/#diagnostico')

        if form.is_valid():
            diagnostico_guardado = form.save(usuario=usuario)
            if paciente:
                EvaluacionClinica.objects.create(
                    paciente=paciente,
                    nivel_dolor=diagnostico_guardado.nivel_dolor,
                )
                refresh_patient_progress(paciente)
            if active_diagnostic_request:
                active_diagnostic_request.estado = SolicitudModificacionDiagnostico.ESTADO_COMPLETADA
                active_diagnostic_request.save(update_fields=['estado', 'actualizada_en'])
            if diagnostico:
                messages.success(request, "Formulario actualizado correctamente.")
            else:
                messages.success(request, "Formulario enviado correctamente.")
            request.session['show_diagnostic_saved'] = True
            return redirect(f"{reverse('principal')}#inicio")
        messages.error(request, "Por favor, complete todos los campos obligatorios.")
        active_view = 'diagnostico'

    request.session['current_user_role'] = usuario.role
    security_question_items = list(
        SecurityQuestion.objects.filter(user=usuario).values('question', 'is_custom')
    )
    if usuario.is_doctor:
        doctor_patients = list(Paciente.objects.filter(doctor=usuario).select_related('usuario').order_by('-avance'))
        available_patients = Paciente.objects.filter(
            doctor__isnull=True,
        ).select_related('usuario').order_by('nombre')
    dashboard_patients = doctor_dashboard_data(usuario) if usuario.is_doctor else []
    if paciente:
        if usuario.is_paciente:
            refresh_patient_progress(paciente)
        patient_progress_series = paciente.get_progress_series()
    if usuario.is_paciente and paciente:
        calendar_queryset = Sesion.objects.filter(paciente=paciente)
    elif usuario.is_doctor:
        calendar_queryset = Sesion.objects.filter(paciente__doctor=usuario)
    else:
        calendar_queryset = Sesion.objects.none()
    for sesion in calendar_queryset.select_related('paciente').prefetch_related(
        'solicitudes_reagendamiento'
    ).order_by('fecha'):
        fecha_local = timezone.localtime(sesion.fecha)
        solicitudes = list(sesion.solicitudes_reagendamiento.all())
        solicitud_pendiente = next((
            item for item in solicitudes
            if item.estado == SolicitudReagendamiento.ESTADO_PENDIENTE
        ), None)
        solicitud = solicitud_pendiente or (solicitudes[0] if solicitudes else None)
        calendar_entry = {
            'id': sesion.pk,
            'date': fecha_local.date().isoformat(),
            'time': fecha_local.strftime('%H:%M'),
            'objective': sesion.objetivo,
            'patient': sesion.paciente.nombre if usuario.is_doctor else '',
            'status': (
                'reagendamiento_solicitado'
                if solicitud_pendiente and sesion.estado == Sesion.ESTADO_PROGRAMADA else sesion.estado
            ),
            'status_display': (
                'Reagendamiento solicitado'
                if solicitud_pendiente and sesion.estado == Sesion.ESTADO_PROGRAMADA else sesion.get_estado_display()
            ),
            'duration': sesion.duracion_minutos,
            'location': sesion.enlace_ubicacion,
            'note': sesion.nota_objetivo,
            'request': None,
        }
        if solicitud:
            calendar_entry['request'] = {
                'id': solicitud.pk,
                'status': solicitud.estado,
                'status_display': solicitud.get_estado_display(),
                'reason': solicitud.motivo,
                'original_date': timezone.localtime(solicitud.fecha_original).strftime('%d/%m/%Y %H:%M'),
                'requested_date': timezone.localtime(solicitud.fecha_propuesta).strftime('%d/%m/%Y %H:%M'),
                'alternative_date': (
                    timezone.localtime(solicitud.fecha_alternativa).strftime('%d/%m/%Y %H:%M')
                    if solicitud.fecha_alternativa else ''
                ),
                'response': solicitud.respuesta_medico,
            }
        calendar_sessions.append(calendar_entry)

    videos = []
    videos.extend(load_videos())
    videos = add_video_zone_filter_keys(videos)
    if usuario.is_doctor:
        doctor_diagnostic_requests = diagnostic_modification_request_payloads(usuario)
        doctor_routine_history = list(
            RutinaAsignada.objects.filter(
                paciente__doctor=usuario,
            ).select_related('paciente', 'plantilla').order_by('-asignada_en', '-pk')
        )
        doctor_posture_history = posture_configuration_history_payload(usuario, videos)
        doctor_session_history = session_management_history_payload(usuario)
    else:
        doctor_diagnostic_requests = []
        doctor_routine_history = []
        doctor_posture_history = []
        doctor_session_history = []
    recommendation_zone = (
        diagnostico.zona_afectada if diagnostico and diagnostico.zona_afectada
        else paciente.zona_afectada if paciente and usuario.is_paciente else ''
    )
    recommended_videos = recommended_videos_for_zone(videos, recommendation_zone)
    videos_page_catalog, _ = prioritize_recommended_videos(videos, recommendation_zone)
    page_size = VIDEO_PAGE_SIZE
    videos_page = videos_page_catalog[:page_size]
    videos_by_id = {video['video_id']: (index, video) for index, video in enumerate(videos)}
    recent_history = recent_video_history(
        videos,
        current_user_email,
        request.GET.get('viewed_page', 1),
    )
    completed_history = completed_video_history(
        videos_by_id,
        current_user_email,
        request.GET.get('completed_page', 1),
        paciente=paciente if usuario.is_paciente else None,
    )
    completed_event_count = completed_history['count']
    patient_progress = patient_progress_payload(paciente, videos) if paciente and usuario.is_paciente else None
    if usuario.is_doctor:
        routine_templates, routine_template_data = routine_template_payloads(usuario)
        clinical_metric_catalog = list(Metrica.objects.order_by('nombre', 'pk'))
        clinical_measurement_formset = MedicionClinicaFormSet(prefix='mediciones')
    else:
        routine_templates, routine_template_data = [], {}
        clinical_metric_catalog = []
        clinical_measurement_formset = None

    return render(request, 'principal.html', {
        'show_security_tips': show_security_tips,
        'show_initial_guide': show_initial_guide,
        'show_diagnostic_saved': show_diagnostic_saved,
        'usuario': usuario,
        'paciente': paciente,
        'doctor_patients': doctor_patients,
        'dashboard_patients': dashboard_patients,
        'pending_reschedule_requests': (
            reschedule_request_payloads(usuario) if usuario.is_doctor else []
        ),
        'diagnostic_modification_requests': (
            doctor_diagnostic_requests
        ),
        'doctor_diagnostic_requests': doctor_diagnostic_requests,
        'doctor_routine_history': doctor_routine_history,
        'doctor_posture_history': doctor_posture_history,
        'doctor_session_history': doctor_session_history,
        'doctor_home_summary': doctor_home_summary(usuario) if usuario.is_doctor else {},
        'patient_diagnostic_modification_request': (
            patient_diagnostic_modification_payload(paciente)
            if usuario.is_paciente else None
        ),
        'patient_reschedule_requests': (
            patient_reschedule_request_payloads(paciente)
            if usuario.is_paciente and paciente else []
        ),
        'available_patients': available_patients,
        'security_question_items': security_question_items,
        'security_predefined_questions': [
            {'key': key, 'question': question}
            for key, question in SECURITY_QUESTION_CHOICES
        ],
        'patient_progress_series': patient_progress_series,
        'calendar_sessions': calendar_sessions,
        'current_user_email': current_user_email,
        'videos': videos_page,
        'videos_total': len(videos),
        'videos_has_next': len(videos) > page_size,
        'videos_next_page': 2,
        'recommendation_zone': recommendation_zone,
        'recommendations_available': bool(recommended_videos),
        'recommendations_count': len(recommended_videos),
        'featured_recommendation': recommended_videos[0] if recommended_videos else None,
        'body_zone_filter_options': BODY_ZONE_FILTER_OPTIONS,
        'video_upload_zone_options': VideoUploadForm.base_fields['category'].choices,
        'form': form,
        'is_diagnostic_update': diagnostico is not None,
        'active_view': active_view,
        'today': timezone.localdate().isoformat(),
        'completed_history': completed_history['items'],
        'completed_history_pagination': completed_history,
        'completed_event_count': completed_event_count,
        'patient_progress': patient_progress,
        'routine_catalog': [
            {'video_id': video['video_id'], 'title': video['title']}
            for video in videos
        ] if usuario.is_doctor else [],
        'routine_videos': [
            {'video_id': video['video_id'], 'title': video['title'], 'catalog_index': index}
            for index, video in enumerate(videos)
        ] if usuario.is_doctor else [],
        'routine_templates': routine_templates,
        'routine_template_data': routine_template_data,
        'routine_weekdays': [(0, 'L'), (1, 'M'), (2, 'X'), (3, 'J'), (4, 'V'), (5, 'S'), (6, 'D')],
        'clinical_metric_catalog': clinical_metric_catalog,
        'clinical_measurement_formset': clinical_measurement_formset,
        'recent_videos': recent_history['items'],
        'recent_history_pagination': recent_history,
    })


@require_login
@require_POST
def update_appearance_preference(request):
    usuario = Usuario.objects.filter(email=request.session.get('current_user')).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    try:
        data = json.loads(request.body or b'{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)

    preference = data.get('preference')
    value = data.get('value')
    if preference == 'modo_oscuro' and isinstance(value, bool):
        field_name = 'modo_oscuro'
    elif preference == 'tamano_letra' and isinstance(value, str) and value in {'normal', 'large', 'xlarge'}:
        field_name = 'tamano_letra'
    elif preference == 'desactivar_animaciones' and isinstance(value, bool):
        field_name = 'desactivar_animaciones'
    elif preference == 'zona_horaria' and isinstance(value, str) and value in available_timezones():
        field_name = 'zona_horaria'
    elif preference == 'recordatorios_activos' and isinstance(value, bool):
        field_name = 'recordatorios_activos'
    elif preference == 'resumen_semanal_activo' and isinstance(value, bool):
        field_name = 'resumen_semanal_activo'
    else:
        return JsonResponse({'success': False, 'error': 'La preferencia no es válida.'}, status=400)

    setattr(usuario, field_name, value)
    usuario.save(update_fields=[field_name])
    return JsonResponse({'success': True, 'preference': field_name, 'value': value})


@require_login
@require_POST
def add_paciente_view(request):
    current_user_email = request.session.get('current_user', '')
    usuario = Usuario.objects.filter(
        email__iexact=current_user_email,
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    wants_json = request_prefers_json(request)

    def finish(message, success=False, status=200, invitation_sent=False):
        if wants_json:
            return JsonResponse({
                'success': success,
                'message': message,
                'invitation_sent': invitation_sent,
            }, status=status)
        if success:
            messages.success(request, message)
        else:
            messages.error(request, message)
        return redirect('principal')

    if not usuario:
        return finish('Solo un especialista puede añadir pacientes.', status=403)

    existing_patient_id = (request.POST.get('existing_patient_id') or '').strip()
    if existing_patient_id:
        try:
            patient_id = int(existing_patient_id)
        except ValueError:
            return finish('El paciente seleccionado no está disponible para asignación.', status=400)

        try:
            with transaction.atomic():
                paciente = Paciente.objects.select_for_update().filter(
                    pk=patient_id,
                    doctor__isnull=True,
                ).select_related('usuario').first()
                if not paciente:
                    return finish('El paciente seleccionado no está disponible para asignación.', status=400)
                if not paciente.usuario_id:
                    return finish(
                        'Este paciente aún no tiene cuenta. Regístralo con su correo en «O registra un paciente nuevo» para completar sus datos y enviarle la invitación.',
                        status=400,
                    )
                updated = Paciente.objects.filter(
                    pk=patient_id,
                    doctor__isnull=True,
                ).update(doctor=usuario)
                if not updated:
                    return finish('El paciente seleccionado no está disponible para asignación.', status=400)
        except IntegrityError:
            return finish('El paciente seleccionado no está disponible para asignación.', status=400)
        return finish(f'Paciente {paciente.nombre} asignado correctamente.', success=True)

    nombre = (request.POST.get('nombre') or '').strip()
    email = request.POST.get('email') or ''
    telefono = request.POST.get('telefono') or ''
    edad = request.POST.get('edad') or ''
    zona_afectada = (request.POST.get('zona_afectada') or '').strip()

    if len(nombre) < 3:
        return finish('Ingresa el nombre completo del paciente.', status=400)

    try:
        from crear_cuenta.services import crear_paciente_con_cuenta

        paciente, created, invitation_sent, invitation_error = crear_paciente_con_cuenta(
            doctor=usuario,
            nombre=nombre,
            email=email,
            telefono=telefono,
            edad=edad,
            zona_afectada=zona_afectada,
            request=request,
        )
    except ValidationError as error:
        return finish(error.messages[0], status=400)
    except IntegrityError:
        return finish('Ya existe una cuenta con ese correo.', status=400)

    if invitation_sent:
        message = f'Paciente {paciente.nombre} creado y se envió la invitación a su correo.'
    else:
        message = 'Paciente creado, pero no se pudo enviar la invitación. Puedes reenviarla desde su expediente.'
        if invitation_error:
            logger.warning('No se pudo enviar la invitación de paciente_id=%s.', paciente.pk)
    return finish(
        message,
        success=True,
        invitation_sent=invitation_sent,
    )


@require_login
@require_POST
@cache_control(no_store=True)
def resend_patient_invitation(request, paciente_id):
    paciente = dashboard_patient_for_doctor(request, paciente_id)
    if not paciente:
        return JsonResponse({
            'success': False,
            'message': 'No tienes permiso para enviar esta invitación.',
            'invitation_sent': False,
        }, status=403)

    if not patient_invitation_pending(paciente):
        return JsonResponse({
            'success': False,
            'message': 'Este paciente no tiene una invitación pendiente.',
            'invitation_sent': False,
        }, status=400)

    if not cache.add(f'patient-invitation-resend:{paciente.pk}', '1', timeout=60):
        return JsonResponse({
            'success': False,
            'message': 'Espera un minuto antes de reenviar la invitación.',
            'invitation_sent': False,
        }, status=429)

    from crear_cuenta.invitations import enviar_invitacion_paciente

    enviado, _ = enviar_invitacion_paciente(
        request,
        paciente.usuario,
        paciente,
        paciente.doctor,
    )
    if not enviado:
        return JsonResponse({
            'success': False,
            'message': 'No se pudo enviar la invitación. Intenta nuevamente en un minuto.',
            'invitation_sent': False,
        }, status=502)
    return JsonResponse({
        'success': True,
        'message': 'La invitación se envió al correo del paciente.',
        'invitation_sent': True,
    })


@require_login
def paciente_detail_api(request, paciente_id):
    paciente = get_object_or_404(Paciente, pk=paciente_id)
    current_doctor = get_object_or_404(
        Usuario,
        email=request.session.get('current_user', ''),
        role='doctor',
    )
    if paciente.doctor_id != current_doctor.pk:
        return JsonResponse({'error': 'No tienes permiso para consultar este expediente.'}, status=403)
    return JsonResponse({'paciente': paciente_detail_payload(paciente)})


@require_login
@require_POST
@transaction.atomic
def reschedule_session_view(request, paciente_id, sesion_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse({'success': False, 'error': 'Solo el especialista asignado puede reagendar esta cita.'}, status=403)

    sesion = get_object_or_404(
        Sesion.objects.select_for_update(),
        pk=sesion_id,
        paciente_id=paciente_id,
        paciente__doctor=doctor,
    )
    if sesion.estado != Sesion.ESTADO_PROGRAMADA:
        return JsonResponse({'success': False, 'error': 'Solo se pueden reagendar sesiones programadas.'}, status=409)
    if SolicitudReagendamiento.objects.filter(
        sesion=sesion,
        estado=SolicitudReagendamiento.ESTADO_PENDIENTE,
    ).exists():
        return JsonResponse({
            'success': False,
            'error': 'Resuelve primero la solicitud pendiente de esta cita.',
        }, status=409)

    form = RescheduleSessionForm(request.POST)
    if not form.is_valid():
        return JsonResponse({
            'success': False,
            'error': form.errors.get('fecha', ['Ingresa una fecha válida.'])[0],
        }, status=400)

    conflicto = session_schedule_conflict(
        sesion.paciente,
        form.cleaned_data['fecha'],
        sesion.duracion_minutos,
        exclude_session_id=sesion.pk,
    )
    if conflicto:
        return JsonResponse({'success': False, 'error': conflicto}, status=409)

    fecha_anterior = sesion.fecha
    sesion.fecha = form.cleaned_data['fecha']
    sesion.save(update_fields=['fecha'])
    if fecha_anterior != sesion.fecha:
        record_session_management(
            sesion,
            doctor=doctor,
            actor=doctor,
            action=RegistroGestionSesion.ACCION_FECHA_CAMBIADA,
            old_date=fecha_anterior,
            new_date=sesion.fecha,
        )
    fecha_local = timezone.localtime(sesion.fecha)
    return JsonResponse({
        'success': True,
        'session_id': sesion.pk,
        'fecha': fecha_local.isoformat(),
        'fecha_local': fecha_local.strftime('%Y-%m-%dT%H:%M'),
        'fecha_display': fecha_local.strftime('%d/%m/%Y %H:%M'),
    })


def session_schedule_conflict(paciente, fecha, duracion_minutos, exclude_session_id=None):
    candidate_end = fecha + timedelta(minutes=duracion_minutos)
    if paciente.doctor_id:
        Usuario.objects.select_for_update().get(pk=paciente.doctor_id)
    overlapping_sessions = Sesion.objects.filter(
        estado=Sesion.ESTADO_PROGRAMADA,
    ).filter(
        Q(paciente=paciente) | Q(paciente__doctor_id=paciente.doctor_id)
        if paciente.doctor_id else Q(paciente=paciente)
    )
    if exclude_session_id is not None:
        overlapping_sessions = overlapping_sessions.exclude(pk=exclude_session_id)

    for existing in overlapping_sessions.select_related('paciente'):
        existing_end = existing.fecha + timedelta(minutes=existing.duracion_minutos)
        if fecha < existing_end and existing.fecha < candidate_end:
            same_patient = existing.paciente_id == paciente.pk
            same_doctor = bool(paciente.doctor_id and existing.paciente.doctor_id == paciente.doctor_id)
            if same_patient and same_doctor:
                return 'El horario se cruza con otra sesión del paciente y del médico asignado.'
            if same_patient:
                return 'El paciente ya tiene otra sesión en ese horario.'
            return 'El médico ya tiene otra sesión en ese horario.'
    return None


def notify_reschedule_patient(solicitud):
    paciente = solicitud.sesion.paciente
    fecha_original = timezone.localtime(solicitud.fecha_original).strftime('%d/%m/%Y %H:%M')
    medico = solicitud.revisada_por.nombre if solicitud.revisada_por else 'asignado'
    if solicitud.estado == SolicitudReagendamiento.ESTADO_PENDIENTE and solicitud.fecha_alternativa:
        message = f'El médico {medico} propuso otra fecha para tu solicitud de sesión del {fecha_original}.'
        message += (
            f' La fecha alternativa es el '
            f'{timezone.localtime(solicitud.fecha_alternativa).strftime("%d/%m/%Y %H:%M")}.'
        )
    elif solicitud.estado == SolicitudReagendamiento.ESTADO_APROBADA:
        message = f'El médico {medico} aprobó tu solicitud de cambio de sesión del {fecha_original}.'
        message += (
            f' La nueva sesión será el '
            f'{timezone.localtime(solicitud.sesion.fecha).strftime("%d/%m/%Y %H:%M")}.'
        )
    else:
        message = f'El médico {medico} rechazó tu solicitud de cambio de sesión del {fecha_original}.'
    if solicitud.respuesta_medico:
        message += f'\n\nRespuesta: {solicitud.respuesta_medico}'

    try:
        send_mail(
            'Actualización de tu solicitud de sesión - Nexo ReV',
            f'Hola {paciente.nombre},\n\n{message}\n\nSaludos,\nEl equipo de Nexo ReV',
            settings.DEFAULT_FROM_EMAIL,
            [paciente.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            'No se pudo notificar al paciente %s sobre la solicitud de reagendamiento %s.',
            paciente.email,
            solicitud.pk,
        )


@require_login
@require_POST
def create_reschedule_request(request, sesion_id):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_PACIENTE,
        is_active=True,
    ).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Solo el paciente puede solicitar un cambio.'}, status=403)

    paciente = Paciente.objects.filter(
        Q(usuario=usuario) | Q(email=usuario.email, usuario__isnull=True)
    ).first()
    if not paciente:
        return JsonResponse({'success': False, 'error': 'No se encontró tu expediente de paciente.'}, status=404)
    sesion = get_object_or_404(
        Sesion,
        pk=sesion_id,
        paciente=paciente,
        estado=Sesion.ESTADO_PROGRAMADA,
    )
    if sesion.fecha <= timezone.now():
        return JsonResponse({'success': False, 'error': 'Solo puedes solicitar cambios para sesiones futuras.'}, status=409)

    form = RescheduleSessionForm({'fecha': request.POST.get('fecha_propuesta', '')})
    motivo = request.POST.get('motivo', '').strip()
    if not motivo or len(motivo) > 2000:
        return JsonResponse({
            'success': False,
            'error': 'Indica un motivo de hasta 2000 caracteres.',
        }, status=400)
    if not form.is_valid():
        return JsonResponse({
            'success': False,
            'error': form.errors.get('fecha', ['Ingresa una fecha propuesta válida.'])[0],
        }, status=400)

    if SolicitudReagendamiento.objects.filter(
        sesion=sesion,
        estado=SolicitudReagendamiento.ESTADO_PENDIENTE,
    ).exists():
        return JsonResponse({
            'success': False,
            'error': 'Esta sesión ya tiene una solicitud pendiente.',
        }, status=409)
    try:
        with transaction.atomic():
            solicitud = SolicitudReagendamiento.objects.create(
                sesion=sesion,
                motivo=motivo,
                fecha_original=sesion.fecha,
                fecha_propuesta=form.cleaned_data['fecha'],
            )
    except IntegrityError:
        return JsonResponse({
            'success': False,
            'error': 'Esta sesión ya tiene una solicitud pendiente.',
        }, status=409)

    return JsonResponse({
        'success': True,
        'session_id': sesion.pk,
        'request': {
            'id': solicitud.pk,
            'status': solicitud.estado,
            'status_display': solicitud.get_estado_display(),
            'reason': solicitud.motivo,
            'original_date': timezone.localtime(solicitud.fecha_original).strftime('%d/%m/%Y %H:%M'),
            'requested_date': timezone.localtime(solicitud.fecha_propuesta).strftime('%d/%m/%Y %H:%M'),
            'alternative_date': '',
            'response': '',
        },
    }, status=201)


@require_login
@require_POST
@transaction.atomic
def create_diagnostic_modification_request(request):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_PACIENTE,
        is_active=True,
    ).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Solo los pacientes pueden solicitar modificaciones.'}, status=403)

    diagnostico = Diagnostico.objects.select_for_update().filter(usuario=usuario).first()
    paciente = Paciente.objects.filter(usuario=usuario).first()
    if not diagnostico or not paciente:
        return JsonResponse({'success': False, 'error': 'Primero debes guardar tu diagnóstico inicial.'}, status=400)

    bloqueo = SolicitudModificacionDiagnostico.objects.filter(
        diagnostico=diagnostico,
        solicitante=usuario,
        estado__in=[
            SolicitudModificacionDiagnostico.ESTADO_PENDIENTE,
            SolicitudModificacionDiagnostico.ESTADO_APROBADA,
        ],
    ).exists()
    if bloqueo:
        return JsonResponse({'success': False, 'error': 'Ya existe una solicitud pendiente o aprobada.'}, status=409)

    motivo = request.POST.get('motivo', '').strip()
    if len(motivo) > 2000:
        return JsonResponse({'success': False, 'error': 'El motivo no puede superar 2000 caracteres.'}, status=400)

    solicitud = SolicitudModificacionDiagnostico.objects.create(
        diagnostico=diagnostico,
        paciente=paciente,
        solicitante=usuario,
        motivo=motivo,
    )
    return JsonResponse({
        'success': True,
        'request': {
            'id': solicitud.pk,
            'status': solicitud.estado,
            'status_display': solicitud.get_estado_display(),
            'reason': solicitud.motivo,
            'response': '',
        },
    }, status=201)


@require_login
@require_POST
@transaction.atomic
def review_diagnostic_modification_request(request, solicitud_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse({'success': False, 'error': 'Solo los profesionales pueden revisar esta solicitud.'}, status=403)

    solicitud = get_object_or_404(
        SolicitudModificacionDiagnostico.objects.select_for_update().select_related(
            'paciente', 'diagnostico', 'solicitante',
        ),
        pk=solicitud_id,
        paciente__doctor=doctor,
    )
    if solicitud.estado != SolicitudModificacionDiagnostico.ESTADO_PENDIENTE:
        return JsonResponse({'success': False, 'error': 'La solicitud ya fue resuelta.'}, status=409)

    accion = request.POST.get('accion', '')
    if accion not in {'aprobar', 'rechazar'}:
        return JsonResponse({'success': False, 'error': 'Selecciona aprobar o rechazar.'}, status=400)
    respuesta = request.POST.get('respuesta', '').strip()
    if len(respuesta) > 1000:
        return JsonResponse({'success': False, 'error': 'La respuesta no puede superar 1000 caracteres.'}, status=400)

    solicitud.estado = (
        SolicitudModificacionDiagnostico.ESTADO_APROBADA
        if accion == 'aprobar'
        else SolicitudModificacionDiagnostico.ESTADO_RECHAZADA
    )
    solicitud.respuesta_medico = respuesta
    solicitud.revisada_por = doctor
    solicitud.save(update_fields=['estado', 'respuesta_medico', 'revisada_por', 'actualizada_en'])
    return JsonResponse({
        'success': True,
        'status': solicitud.estado,
        'status_display': solicitud.get_estado_display(),
    })


@require_login
@require_POST
@transaction.atomic
def review_reschedule_request(request, solicitud_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse({'success': False, 'error': 'Solo el médico asignado puede revisar solicitudes.'}, status=403)

    solicitud = get_object_or_404(
        SolicitudReagendamiento.objects.select_for_update().select_related('sesion', 'sesion__paciente'),
        pk=solicitud_id,
        sesion__paciente__doctor=doctor,
    )
    if solicitud.estado != SolicitudReagendamiento.ESTADO_PENDIENTE:
        return JsonResponse({'success': False, 'error': 'La solicitud ya fue resuelta.'}, status=409)

    accion = request.POST.get('accion', '')
    respuesta = request.POST.get('respuesta', '').strip()
    if len(respuesta) > 1000:
        return JsonResponse({'success': False, 'error': 'La respuesta no puede superar 1000 caracteres.'}, status=400)
    if accion == 'proponer':
        form = RescheduleSessionForm({'fecha': request.POST.get('fecha_alternativa', '')})
        if not form.is_valid():
            return JsonResponse({
                'success': False,
                'error': form.errors.get('fecha', ['Ingresa una fecha alternativa válida.'])[0],
            }, status=400)
        solicitud.fecha_alternativa = form.cleaned_data['fecha']
        solicitud.respuesta_medico = respuesta
    elif accion in {'aprobar', 'rechazar'}:
        if accion == 'aprobar':
            fecha_aprobada = solicitud.fecha_alternativa or solicitud.fecha_propuesta
            if fecha_aprobada <= timezone.now():
                return JsonResponse({
                    'success': False,
                    'error': 'La fecha propuesta ya pasó; solicita una nueva fecha.',
                }, status=409)
            sesion = Sesion.objects.select_for_update().get(pk=solicitud.sesion_id)
            if sesion.estado != Sesion.ESTADO_PROGRAMADA:
                return JsonResponse({
                    'success': False,
                    'error': 'Esta sesión ya no está programada y no puede reagendarse.',
                }, status=409)
            conflicto = session_schedule_conflict(
                sesion.paciente,
                fecha_aprobada,
                sesion.duracion_minutos,
                exclude_session_id=sesion.pk,
            )
            if conflicto:
                return JsonResponse({'success': False, 'error': conflicto}, status=409)
            fecha_anterior = sesion.fecha
            sesion.fecha = fecha_aprobada
            sesion.save(update_fields=['fecha'])
            if fecha_anterior != sesion.fecha:
                record_session_management(
                    sesion,
                    doctor=doctor,
                    actor=doctor,
                    action=RegistroGestionSesion.ACCION_FECHA_CAMBIADA,
                    old_date=fecha_anterior,
                    new_date=sesion.fecha,
                )
            solicitud.estado = SolicitudReagendamiento.ESTADO_APROBADA
        else:
            solicitud.estado = SolicitudReagendamiento.ESTADO_RECHAZADA
        solicitud.respuesta_medico = respuesta
    else:
        return JsonResponse({'success': False, 'error': 'Selecciona una decisión válida.'}, status=400)

    solicitud.revisada_por = doctor
    solicitud.save()
    notify_reschedule_patient(solicitud)
    return JsonResponse({
        'success': True,
        'request_id': solicitud.pk,
        'session_id': solicitud.sesion_id,
        'patient_id': solicitud.sesion.paciente_id,
        'status': solicitud.estado,
        'status_display': solicitud.get_estado_display(),
        'alternative_date': (
            timezone.localtime(solicitud.fecha_alternativa).strftime('%d/%m/%Y %H:%M')
            if solicitud.fecha_alternativa else ''
        ),
        'session_date_local': timezone.localtime(solicitud.sesion.fecha).strftime('%Y-%m-%dT%H:%M'),
        'session_date_display': timezone.localtime(solicitud.sesion.fecha).strftime('%d/%m/%Y %H:%M'),
    })


@require_login
@require_POST
@transaction.atomic
def respond_to_reschedule_proposal(request, solicitud_id):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_PACIENTE,
        is_active=True,
    ).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Solo el paciente puede responder a la propuesta.'}, status=403)

    paciente = Paciente.objects.filter(
        Q(usuario=usuario) | Q(email=usuario.email, usuario__isnull=True)
    ).first()
    solicitud = get_object_or_404(
        SolicitudReagendamiento.objects.select_for_update().select_related('sesion', 'sesion__paciente'),
        pk=solicitud_id,
        sesion__paciente=paciente,
    )
    if (
        solicitud.estado != SolicitudReagendamiento.ESTADO_PENDIENTE
        or solicitud.fecha_alternativa is None
    ):
        return JsonResponse({'success': False, 'error': 'No hay una propuesta pendiente para responder.'}, status=409)

    accion = request.POST.get('accion', '')
    if accion == 'aceptar':
        if solicitud.fecha_alternativa <= timezone.now():
            return JsonResponse({
                'success': False,
                'error': 'La fecha propuesta ya pasó; solicita una nueva fecha.',
            }, status=409)
        sesion = Sesion.objects.select_for_update().get(pk=solicitud.sesion_id)
        if sesion.estado != Sesion.ESTADO_PROGRAMADA:
            return JsonResponse({
                'success': False,
                'error': 'Esta sesión ya no está programada y no puede reagendarse.',
            }, status=409)
        conflicto = session_schedule_conflict(
            sesion.paciente,
            solicitud.fecha_alternativa,
            sesion.duracion_minutos,
            exclude_session_id=sesion.pk,
        )
        if conflicto:
            return JsonResponse({'success': False, 'error': conflicto}, status=409)
        fecha_anterior = sesion.fecha
        sesion.fecha = solicitud.fecha_alternativa
        sesion.save(update_fields=['fecha'])
        if fecha_anterior != sesion.fecha:
            record_session_management(
                sesion,
                doctor=sesion.paciente.doctor,
                actor=usuario,
                action=RegistroGestionSesion.ACCION_FECHA_CAMBIADA,
                old_date=fecha_anterior,
                new_date=sesion.fecha,
            )
        solicitud.estado = SolicitudReagendamiento.ESTADO_APROBADA
    elif accion == 'rechazar':
        solicitud.estado = SolicitudReagendamiento.ESTADO_RECHAZADA
    else:
        return JsonResponse({'success': False, 'error': 'Selecciona una respuesta válida.'}, status=400)
    solicitud.save(update_fields=['estado', 'actualizada_en'])
    return JsonResponse({
        'success': True,
        'request_id': solicitud.pk,
        'session_id': solicitud.sesion_id,
        'status': solicitud.estado,
        'status_display': solicitud.get_estado_display(),
        'session_date_local': timezone.localtime(solicitud.sesion.fecha).strftime('%Y-%m-%dT%H:%M'),
        'session_date_display': timezone.localtime(solicitud.sesion.fecha).strftime('%d/%m/%Y %H:%M'),
    })


@require_login
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
def doctor_dashboard_data_api(request):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse({'error': 'Solo un especialista puede consultar el dashboard.'}, status=403)
    return JsonResponse({
        'patients': doctor_dashboard_data(doctor),
        'pending_reschedule_requests': reschedule_request_payloads(doctor),
        'summary': doctor_home_summary(doctor),
    })


@require_login
@require_GET
def doctor_history_data_api(request):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse({'success': False, 'error': 'Solo un profesional activo puede consultar este historial.'}, status=403)

    videos = add_video_zone_filter_keys(load_videos())
    routines = RutinaAsignada.objects.filter(
        paciente__doctor=doctor,
    ).select_related('paciente').order_by('-asignada_en', '-pk')
    return JsonResponse({
        'success': True,
        'diagnostic_requests': diagnostic_modification_request_payloads(doctor),
        'routines': [
            {
                'title': item.titulo,
                'patient': item.paciente.nombre,
                'assigned_at': timezone.localtime(item.asignada_en).strftime('%d/%m/%Y %H:%M'),
                'start': item.fecha_inicio.strftime('%d/%m/%Y'),
                'end': item.fecha_fin.strftime('%d/%m/%Y'),
            }
            for item in routines
        ],
        'posture': posture_configuration_history_payload(doctor, videos),
        'sessions': session_management_history_payload(doctor),
    })


def dashboard_patient_for_doctor(request, paciente_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return None
    return Paciente.objects.filter(pk=paciente_id, doctor=doctor).first()


@require_login
@require_POST
def register_clinical_evaluation(request, paciente_id):
    paciente = dashboard_patient_for_doctor(request, paciente_id)
    if not paciente:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'Solo el especialista asignado puede registrar evaluaciones.'}, status=403)
        return HttpResponseForbidden('Solo el especialista asignado puede registrar evaluaciones.')

    form = EvaluacionClinicaForm(request.POST)
    formset_data = request.POST.copy()
    formset_prefix = 'mediciones'
    if f'{formset_prefix}-TOTAL_FORMS' not in formset_data:
        formset_data.update({
            f'{formset_prefix}-TOTAL_FORMS': '0',
            f'{formset_prefix}-INITIAL_FORMS': '0',
            f'{formset_prefix}-MIN_NUM_FORMS': '0',
            f'{formset_prefix}-MAX_NUM_FORMS': '1000',
        })
    evaluation = form.save(commit=False)
    evaluation.paciente = paciente
    formset = MedicionClinicaFormSet(
        formset_data,
        instance=evaluation,
        prefix=formset_prefix,
    )
    if form.is_valid() and formset.is_valid():
        with transaction.atomic():
            evaluation.save()
            formset.instance = evaluation
            formset.save()
            refresh_patient_progress(paciente)
        message = f'Evaluación clínica de {paciente.nombre} registrada.'
        if request_prefers_json(request):
            return JsonResponse({'success': True, 'message': message})
        messages.success(request, message)
    else:
        errors = [
            error for errors in form.errors.values() for error in errors
        ]
        errors.extend(str(error) for error in formset.non_form_errors())
        errors.extend(
            str(error)
            for measurement_form in formset.forms
            for field_errors in measurement_form.errors.values()
            for error in field_errors
        )
        message = 'No se pudo registrar la evaluación: ' + ' '.join(errors)
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': message}, status=400)
        messages.error(request, message)
    return redirect('/principal/#inicio')


@require_login
@require_POST
def create_metric(request):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        return JsonResponse(
            {'success': False, 'error': 'Solo un médico activo puede crear métricas.'},
            status=403,
        )

    form = MetricaForm(request.POST)
    if not form.is_valid():
        errors = ' '.join(
            error for field_errors in form.errors.values() for error in field_errors
        )
        return JsonResponse({'success': False, 'error': errors}, status=400)

    try:
        with transaction.atomic():
            metrica = form.save(commit=False)
            metrica.creado_por = doctor
            metrica.save()
    except IntegrityError:
        if Metrica.objects.filter(nombre__iexact=form.cleaned_data['nombre']).exists():
            return JsonResponse({
                'success': False,
                'error': 'Ya existe una métrica con ese nombre, sin distinguir mayúsculas.',
            }, status=400)
        raise

    return JsonResponse({
        'success': True,
        'metric': {
            'id': metrica.pk,
            'name': metrica.nombre,
            'unit': metrica.unidad,
            'direction': metrica.direccion_mejora,
            'valueMin': str(metrica.valor_min) if metrica.valor_min is not None else None,
            'valueMax': str(metrica.valor_max) if metrica.valor_max is not None else None,
        },
    })


@require_login
@require_POST
def add_therapeutic_goal(request, paciente_id):
    paciente = dashboard_patient_for_doctor(request, paciente_id)
    if not paciente:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'Solo el especialista asignado puede registrar objetivos.'}, status=403)
        return HttpResponseForbidden('Solo el especialista asignado puede registrar objetivos.')

    form = ObjetivoTerapeuticoForm(request.POST)
    if form.is_valid():
        goal = form.save(commit=False)
        goal.paciente = paciente
        goal.save()
        refresh_patient_progress(paciente)
        message = f'Objetivo terapéutico añadido para {paciente.nombre}.'
        if request_prefers_json(request):
            return JsonResponse({'success': True, 'message': message})
        messages.success(request, message)
    else:
        message = 'No se pudo añadir el objetivo: ' + ' '.join(
            error for errors in form.errors.values() for error in errors
        )
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': message}, status=400)
        messages.error(request, message)
    return redirect('/principal/#inicio')


@require_login
@require_POST
@transaction.atomic
def schedule_session(request, paciente_id):
    paciente = dashboard_patient_for_doctor(request, paciente_id)
    if not paciente:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'Solo el especialista asignado puede agendar sesiones.'}, status=403)
        return HttpResponseForbidden('Solo el especialista asignado puede agendar sesiones.')

    form = ScheduleSessionForm(request.POST, paciente=paciente)
    if form.is_valid():
        session = form.save(commit=False)
        session.paciente = paciente
        session.objetivo = (
            session.objetivo_terapeutico.nombre
            if session.objetivo_terapeutico else 'Sesión general'
        )
        conflicto = session_schedule_conflict(
            paciente,
            session.fecha,
            session.duracion_minutos,
        )
        if conflicto:
            message = 'No se pudo agendar la sesión: ' + conflicto
            if request_prefers_json(request):
                return JsonResponse({'success': False, 'error': message}, status=409)
            messages.error(request, message)
            return redirect('/principal/#inicio')
        session.save()
        record_session_management(
            session,
            doctor=paciente.doctor,
            actor=paciente.doctor,
            action=RegistroGestionSesion.ACCION_ASIGNADA,
            new_date=session.fecha,
        )
        refresh_patient_progress(paciente)
        message = f'Sesión agendada para {paciente.nombre}.'
        if request_prefers_json(request):
            local_date = timezone.localtime(session.fecha)
            return JsonResponse({
                'success': True,
                'message': message,
                'session': {
                    'id': session.pk,
                    'date': local_date.date().isoformat(),
                    'time': local_date.strftime('%H:%M'),
                    'objective': session.objetivo,
                    'patient': paciente.nombre,
                    'status': session.estado,
                    'status_display': session.get_estado_display(),
                    'duration': session.duracion_minutos,
                    'location': session.enlace_ubicacion,
                    'note': session.nota_objetivo,
                    'request': None,
                },
            })
        messages.success(request, message)
    else:
        message = 'No se pudo agendar la sesión: ' + ' '.join(
            error for errors in form.errors.values() for error in errors
        )
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': message}, status=400)
        messages.error(request, message)
    if request_prefers_json(request):
        return JsonResponse({'success': True, 'message': f'Sesión agendada para {paciente.nombre}.'})
    return redirect('/principal/#inicio')


def record_session_management(
    session,
    *,
    doctor,
    actor,
    action,
    old_date=None,
    new_date=None,
    old_state='',
    new_state='',
):
    RegistroGestionSesion.objects.create(
        doctor=doctor,
        realizado_por=actor,
        paciente=session.paciente,
        sesion=session,
        objetivo=session.objetivo,
        accion=action,
        fecha_anterior=old_date,
        fecha_nueva=new_date,
        estado_anterior=old_state,
        estado_nuevo=new_state,
    )


@require_login
@require_POST
@transaction.atomic
def complete_session(request, sesion_id):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        role=Usuario.ROLE_DOCTOR,
        is_active=True,
    ).first()
    if not doctor:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'Solo un especialista puede registrar sesiones.'}, status=403)
        return HttpResponseForbidden('Solo un especialista puede registrar sesiones.')

    session = get_object_or_404(
        Sesion.objects.select_for_update(),
        pk=sesion_id,
        paciente__doctor=doctor,
    )
    if session.estado != Sesion.ESTADO_PROGRAMADA:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'La sesión ya no está programada.'}, status=409)
        messages.info(request, 'La sesión ya no está programada.')
        return redirect('/principal/#inicio')

    new_status = request.POST.get('estado', Sesion.ESTADO_COMPLETADA)
    if new_status not in {
        Sesion.ESTADO_COMPLETADA,
        Sesion.ESTADO_CANCELADA,
        Sesion.ESTADO_NO_ASISTIO,
    }:
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'Selecciona un estado válido para la sesión.'}, status=400)
        return HttpResponseForbidden('Selecciona un estado válido para la sesión.')
    if new_status in {Sesion.ESTADO_COMPLETADA, Sesion.ESTADO_NO_ASISTIO} and session.fecha > timezone.now():
        if request_prefers_json(request):
            return JsonResponse({'success': False, 'error': 'No se puede registrar este estado antes de la fecha de la sesión.'}, status=409)
        return HttpResponseForbidden('No se puede registrar este estado antes de la fecha de la sesión.')

    old_status = session.estado
    session.estado = new_status
    session.realizada = new_status == Sesion.ESTADO_COMPLETADA
    session.activo = new_status != Sesion.ESTADO_CANCELADA
    session.realizada_en = timezone.now() if session.realizada else None
    session.save(update_fields=['estado', 'realizada', 'activo', 'realizada_en'])
    record_session_management(
        session,
        doctor=doctor,
        actor=doctor,
        action=RegistroGestionSesion.ACCION_ESTADO_CAMBIADO,
        old_state=old_status,
        new_state=new_status,
    )
    refresh_patient_progress(session.paciente)
    status_label = session.get_estado_display().lower()
    if request_prefers_json(request):
        return JsonResponse({
            'success': True,
            'session_id': session.pk,
            'status': session.estado,
            'status_display': session.get_estado_display(),
        })
    messages.success(request, f'Sesión de {session.paciente.nombre} actualizada: {status_label}.')
    return redirect('/principal/#inicio')


def paciente_detail_payload(paciente):
    clinical_evaluations = list(paciente.evaluaciones.order_by('-fecha', '-pk'))
    measurements = load_measurements_for_evaluations(clinical_evaluations)
    measurement_payloads = measurements_by_evaluation(measurements)
    evaluations = []
    for item in clinical_evaluations:
        item_measurements = measurement_payloads.get(item.pk, [])
        primary_measurement = next(
            (measurement for measurement in item_measurements if not measurement['isEva']),
            None,
        )
        evaluations.append({
            'date': timezone.localtime(item.fecha).strftime('%d/%m/%Y %H:%M'),
            'date_iso': timezone.localtime(item.fecha).isoformat(),
            'pain': item.nivel_dolor,
            'metric': primary_measurement['name'] if primary_measurement else '',
            'value': primary_measurement['value'] if primary_measurement else None,
            'unit': primary_measurement['unit'] if primary_measurement else '',
            'measurements': item_measurements,
        })
    goals = []
    for item in paciente.objetivos.select_related('metrica_catalogo').all():
        metrica = item.metrica_catalogo
        goals.append({
            'id': item.pk,
            'name': item.nombre,
            'metricId': item.metrica_catalogo_id,
            'metric': metrica.nombre if metrica else '',
            'direction': item.get_direccion_display(),
            'target': float(item.valor_objetivo),
            'unit': metrica.unidad if metrica else '',
            'createdAt': timezone.localtime(item.creado_en).isoformat(),
        })
    routines = []
    assignments = paciente.rutinas_asignadas.prefetch_related(
        'ejercicios',
        'ocurrencias',
    ).order_by('-fecha_inicio', '-pk')
    for assignment in assignments:
        routines.append({
            'title': assignment.titulo,
            'start': assignment.fecha_inicio.strftime('%d/%m/%Y'),
            'end': assignment.fecha_fin.strftime('%d/%m/%Y'),
            'weekdays': assignment.dias_semana,
            'exercises': [
                {
                    'title': exercise.titulo,
                    'series': exercise.series,
                    'repetitions': exercise.repeticiones,
                    'duration': exercise.duracion_minutos,
                    'notes': exercise.notas_medico,
                }
                for exercise in assignment.ejercicios.all()
            ],
            'occurrences': [
                {
                    'date': occurrence.fecha.strftime('%d/%m/%Y'),
                    'completed': bool(occurrence.completada_en),
                    'pain': occurrence.nivel_dolor,
                    'difficulty': occurrence.get_dificultad_display(),
                    'comment': occurrence.comentario,
                }
                for occurrence in assignment.ocurrencias.all()
            ],
        })

    sesiones = []
    for sesion in paciente.sesiones.prefetch_related('solicitudes_reagendamiento').all():
        fecha_local = timezone.localtime(sesion.fecha)
        solicitud_pendiente = next((
            item for item in sesion.solicitudes_reagendamiento.all()
            if item.estado == SolicitudReagendamiento.ESTADO_PENDIENTE
        ), None)
        sesiones.append({
            'id': sesion.pk,
            'fecha': sesion.fecha.isoformat(),
            'fecha_local': fecha_local.strftime('%Y-%m-%dT%H:%M'),
            'fecha_display': fecha_local.strftime('%d/%m/%Y %H:%M'),
            'objetivo': sesion.objetivo,
            'duracion_minutos': sesion.duracion_minutos,
            'enlace_ubicacion': sesion.enlace_ubicacion,
            'estado': sesion.estado,
            'estado_display': sesion.get_estado_display(),
            'avance': sesion.avance,
            'activo': sesion.activo,
            'nota_objetivo': sesion.nota_objetivo,
            'solicitud_pendiente': (
                {
                    'id': solicitud_pendiente.pk,
                    'motivo': solicitud_pendiente.motivo,
                    'fecha_actual': fecha_local.strftime('%d/%m/%Y %H:%M'),
                    'fecha_solicitada': timezone.localtime(
                        solicitud_pendiente.fecha_propuesta,
                    ).strftime('%d/%m/%Y %H:%M'),
                }
                if solicitud_pendiente else None
            ),
        })

    return {
        'id': paciente.pk,
        'nombre': paciente.nombre,
        'email': paciente.email,
        'edad': paciente.edad,
        'invitationPending': patient_invitation_pending(paciente),
        'zona_afectada': paciente.zona_afectada,
        'avance': paciente.avance,
        'estado': paciente.estado,
        'estado_display': paciente.get_estado_display(),
        'color_estado': paciente.color_estado,
        'doctor_id': paciente.doctor_id,
        'historial_avance': paciente.get_progress_series(),
        'evaluaciones': evaluations,
        'objetivos': goals,
        'rutinas': routines,
        'sesiones': sesiones,
    }


@require_login
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
def diagnostico_view(request, pk=None):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user'),
        is_active=True,
    ).first()
    if not usuario or not usuario.is_paciente:
        return HttpResponseForbidden('Solo los pacientes pueden enviar este formulario.')

    if pk:
        diagnostico = get_object_or_404(Diagnostico, pk=pk, usuario=usuario)
    else:
        diagnostico = Diagnostico.objects.filter(usuario=usuario).first()

    paciente = Paciente.objects.filter(usuario=usuario).first()
    can_modify = False
    if diagnostico:
        can_modify = SolicitudModificacionDiagnostico.objects.filter(
            diagnostico=diagnostico,
            solicitante=usuario,
            estado=SolicitudModificacionDiagnostico.ESTADO_APROBADA,
        ).exists()
    form = DiagnosticoForm(
        request.POST or None,
        instance=diagnostico,
        initial={
            'zona_afectada': (
                diagnostico.zona_afectada if diagnostico and diagnostico.zona_afectada
                else paciente.zona_afectada if paciente else ''
            ),
        },
    )
    if request.method == "POST":
        if diagnostico and not can_modify:
            messages.error(request, 'El diagnóstico no puede modificarse sin aprobación del profesional.')
            return redirect("/principal/#diagnostico")
        if form.is_valid():
            guardado = form.save(usuario=usuario)
            if diagnostico and can_modify:
                SolicitudModificacionDiagnostico.objects.filter(
                    diagnostico=diagnostico,
                    solicitante=usuario,
                    estado=SolicitudModificacionDiagnostico.ESTADO_APROBADA,
                ).update(
                    estado=SolicitudModificacionDiagnostico.ESTADO_COMPLETADA,
                    actualizada_en=timezone.now(),
                )
            messages.success(request, "Formulario enviado correctamente.")
            return redirect("/principal/#diagnostico")
        messages.error(request, "Por favor, complete todos los campos obligatorios.")

    return render(request, "principal/diagnostico.html", {
        'form': form,
        'is_diagnostic_update': diagnostico is not None,
    })


@require_login
def videos_page_view(request):
    videos = add_video_zone_filter_keys(load_videos())
    recommendation_zone = patient_recommendation_zone(request.session.get('current_user', ''))
    videos, _ = prioritize_recommended_videos(videos, recommendation_zone)
    requested_video_id = request.GET.get('video_id')
    if requested_video_id:
        videos = [video for video in videos if video['video_id'] == requested_video_id]
        return render(request, 'principal/partials/video_results.html', {
            'videos': videos,
            'videos_has_next': False,
            'videos_next_page': 1,
        })
    page_number = max(int(request.GET.get('page', 1)), 1)
    start = (page_number - 1) * VIDEO_PAGE_SIZE
    end = start + VIDEO_PAGE_SIZE
    return render(request, 'principal/partials/video_results.html', {
        'videos': videos[start:end],
        'videos_has_next': end < len(videos),
        'videos_next_page': page_number + 1,
    })


@require_login
def history_view(request):
    videos = load_videos()
    videos_by_id = {video['video_id']: (index, video) for index, video in enumerate(videos)}
    email = request.session.get('current_user', '')
    usuario = Usuario.objects.filter(
        email=email,
        is_active=True,
        role=Usuario.ROLE_PACIENTE,
    ).first()
    paciente = Paciente.objects.filter(usuario=usuario).first() if usuario else None
    completed_events = VideoView.objects.filter(
        user_email=email,
        completed=True,
        completed_at__isnull=False,
    )
    completed_history = completed_video_history(
        videos_by_id,
        email,
        request.GET.get('completed_page', 1),
        paciente=paciente,
    )
    recent_history = recent_video_history(
        videos,
        email,
        request.GET.get('viewed_page', 1),
    )
    completed_video_ids = list(completed_events.values_list('video_id', flat=True).distinct())

    def serialize_history_page(history_page, date_field):
        serialized_items = [
            {
                **item,
                date_field: timezone.localtime(item[date_field]).strftime('%d/%m/%Y %H:%M'),
                'replay_url': (
                    reverse('video_detail', args=[item['catalog_index']])
                    if item['catalog_index'] is not None else ''
                ),
            }
            for item in history_page['items']
        ]
        return {
            'items': serialized_items,
            'count': history_page['count'],
            'page': history_page['page'],
            'has_previous': history_page['has_previous'],
            'has_next': history_page['has_next'],
        }

    serialized_completed = serialize_history_page(completed_history, 'completed_at')
    serialized_recent = serialize_history_page(recent_history, 'viewed_at')

    return JsonResponse({
        'count': completed_history['count'],
        'completed_count': completed_history['count'],
        'completed_video_ids': completed_video_ids,
        'items': serialized_completed['items'],
        'completed_videos': serialized_completed,
        'recent_videos': serialized_recent,
    })


@require_login
def surprise_video_view(request):
    videos = load_videos()
    if not videos:
        return render(request, 'principal/partials/featured_video.html', {'video': None})

    email = request.session.get('current_user', '')
    zone_recommendations = recommended_videos_for_zone(
        videos,
        patient_recommendation_zone(email),
    )
    category_counts = VideoView.objects.filter(user_email=email).values('category').annotate(
        total=Count('id')
    ).order_by('-total')
    preferred_category = category_counts.first()['category'] if category_counts else None
    candidates = zone_recommendations or (
        [video for video in videos if video['category'].casefold() == preferred_category.casefold()]
        if preferred_category else videos
    )
    shown_ids = request.session.get('surprise_video_ids', [])
    unseen_candidates = [video for video in candidates if video['video_id'] not in shown_ids]
    if not unseen_candidates:
        shown_ids = []
        unseen_candidates = candidates
    video = random.choice(unseen_candidates or videos)
    request.session['surprise_video_ids'] = [*shown_ids, video['video_id']]
    return render(request, 'principal/partials/featured_video.html', {'video': video})


@require_login
@cache_control(no_cache=True, no_store=True, must_revalidate=True, max_age=0)
def video_detail_view(request, video_index):
    videos = load_videos()
    if video_index < 0 or video_index >= len(videos):
        return redirect('principal')

    video = videos[video_index]
    usuario = Usuario.objects.filter(email=request.session.get('current_user', '')).first()
    completed_today = VideoView.objects.filter(
        user_email=request.session.get('current_user', ''), video_id=video['video_id'],
        completed=True, completed_at__date=timezone.localdate(),
    ).exists()
    assigned_routine_occurrence = None
    if usuario and usuario.role == Usuario.ROLE_PACIENTE:
        paciente = Paciente.objects.filter(usuario=usuario).first()
        occurrences = OcurrenciaRutina.objects.filter(
            asignacion__paciente=paciente,
            asignacion__ejercicios__video_id=video['video_id'],
            fecha=timezone.localdate(),
        ).select_related('asignacion').order_by('pk')
        assigned_routine_occurrence = (
            occurrences.filter(completada_en__isnull=True).first()
            or occurrences.filter(completada_en__isnull=False).first()
        ) if paciente else None
        completed_today = completed_today or bool(
            assigned_routine_occurrence and assigned_routine_occurrence.completada_en
        )
    posture_review_enabled = ConfiguracionPostura.objects.filter(
        video_id=video['video_id'],
        estado=ConfiguracionPostura.ESTADO_HABILITADO,
    ).exists()
    VideoView.objects.create(
        user_email=request.session.get('current_user', ''),
        video_id=video['video_id'],
        category=video['category'],
        posture_review_enabled=posture_review_enabled,
    )
    recommendations = []
    recommendation_ids = set()
    for index, item in enumerate(videos):
        if index == video_index or item['category'].casefold() != video['category'].casefold():
            continue
        if item['video_id'] in recommendation_ids:
            continue
        recommendation_ids.add(item['video_id'])
        recommendations.append({**item, 'catalog_index': index})
    return render(request, 'principal/video_detail.html', {
        'video': video,
        'video_id': video['video_id'],
        'recommendations': recommendations,
        'current_user_email': request.session.get('current_user', ''),
        'usuario': usuario,
        'completed_today': completed_today,
        'assigned_routine_occurrence': assigned_routine_occurrence,
    })


@require_login
@require_POST
def complete_video_view(request, video_index):
    videos = load_videos()
    if video_index < 0 or video_index >= len(videos):
        return JsonResponse({'success': False, 'error': 'Video no encontrado.'}, status=404)

    video = videos[video_index]
    email = request.session.get('current_user', '')
    posture_review_enabled = ConfiguracionPostura.objects.filter(
        video_id=video['video_id'],
        estado=ConfiguracionPostura.ESTADO_HABILITADO,
    ).exists()
    completed_today = VideoView.objects.filter(
        user_email=email, video_id=video['video_id'], completed=True,
        completed_at__date=timezone.localdate(),
    ).order_by('-completed_at').first()
    if completed_today:
        if completed_today.rutina_asignada_id and not completed_today.rutina_asignada.plantilla_id:
            assigned_routine = completed_today.rutina_asignada
            assigned_routine.completada_en = None
            assigned_routine.save(update_fields=['completada_en'])
            if assigned_routine.paciente.usuario_id:
                refresh_patient_progress(assigned_routine.paciente)
        completed_today.completed = False
        completed_today.completed_at = None
        completed_today.rutina_asignada = None
        completed_today.save(update_fields=['completed', 'completed_at', 'rutina_asignada'])
        return JsonResponse({'success': True, 'completed': False, 'title': video['title']})

    viewed_video = VideoView.objects.filter(
        user_email=email,
        video_id=video['video_id'],
        completed=False,
    ).order_by('-viewed_at').first()
    usuario = Usuario.objects.filter(email=email, is_active=True).first()
    paciente = Paciente.objects.filter(usuario=usuario).first() if usuario else None
    assigned_routine = RutinaAsignada.objects.filter(
        paciente=paciente,
        video_id=video['video_id'],
        fecha_programada__lte=timezone.localdate(),
        completada_en__isnull=True,
        plantilla__isnull=True,
    ).order_by('fecha_programada', 'pk').first() if paciente else None
    if viewed_video:
        viewed_video.completed = True
        viewed_video.completed_at = timezone.now()
        viewed_video.rutina_asignada = assigned_routine
        viewed_video.save(update_fields=['completed', 'completed_at', 'rutina_asignada'])
        completed_at = viewed_video.completed_at
    else:
        completed_at = timezone.now()
        VideoView.objects.create(
            user_email=email, video_id=video['video_id'],
            category=video['category'], completed=True, completed_at=completed_at,
            rutina_asignada=assigned_routine,
            posture_review_enabled=posture_review_enabled,
        )

    if assigned_routine:
        assigned_routine.completada_en = completed_at
        assigned_routine.save(update_fields=['completada_en'])
        refresh_patient_progress(paciente)

    return JsonResponse({'success': True, 'completed': True, 'title': video['title'], 'completed_at': completed_at.isoformat(), 'message': random.choice([
        '¡Gran trabajo hoy!',
        '¡Estás más cerca de tu recuperación!',
        '¡Cada rutina cuenta, sigue así!',
        '¡Tu constancia está dando frutos!',
    ]), 'progress': getattr(paciente, 'avance', 0)})


@require_login
@require_POST
def update_profile_view(request):
    usuario = Usuario.objects.filter(email=request.session.get('current_user')).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    try:
        data = json.loads(request.body or b'{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)

    form = ProfileUpdateForm(data, role=usuario.role)
    if not form.is_valid():
        error = next(iter(form.errors.values()))[0]
        return JsonResponse({'success': False, 'error': error}, status=400)

    nombre = form.cleaned_data['nombre']
    email = form.cleaned_data['email']
    telefono = form.cleaned_data['telefono']
    edad = form.cleaned_data['edad']
    existing_users = list(
        Usuario.objects.exclude(pk=usuario.pk).filter(email__iexact=email).order_by('pk')[:2]
    )
    if len(existing_users) > 1:
        return JsonResponse({'success': False, 'error': 'Hay más de un registro con ese correo. Contacta al administrador.'}, status=400)
    if existing_users:
        return JsonResponse({'success': False, 'error': 'Ya existe una cuenta con ese correo.'}, status=400)

    correo_anterior = usuario.email
    paciente = Paciente.objects.filter(usuario=usuario).first()
    if paciente is None:
        paciente = Paciente.objects.filter(email=correo_anterior).first()
    if paciente and email != correo_anterior:
        existing_patients = list(
            Paciente.objects.exclude(pk=paciente.pk)
            .filter(email__iexact=email)
            .order_by('pk')[:2]
        )
        if len(existing_patients) > 1:
            return JsonResponse({'success': False, 'error': 'Hay más de un registro con ese correo. Contacta al administrador.'}, status=400)
        if existing_patients:
            return JsonResponse({'success': False, 'error': 'Ese correo ya está asociado a otro paciente.'}, status=400)

    try:
        from crear_cuenta.services import actualizar_contacto

        with transaction.atomic():
            usuario.nombre = nombre
            usuario.email = email
            usuario.save(update_fields=['nombre', 'email'])

            if paciente:
                paciente.nombre = nombre
                paciente.email = email
                paciente.save(update_fields=['nombre', 'email'])

            actualizar_contacto(
                usuario,
                telefono=telefono,
                edad=edad,
                paciente=paciente,
            )

            if email != correo_anterior:
                VideoView.objects.filter(user_email=correo_anterior).update(user_email=email)
                request.session['current_user'] = email
    except IntegrityError:
        return JsonResponse({'success': False, 'error': 'Ya existe una cuenta con ese correo.'}, status=400)
    except ValidationError as error:
        return JsonResponse({'success': False, 'error': error.messages[0]}, status=400)

    return JsonResponse({
        'success': True,
        'email': email,
        'telefono': telefono,
        'edad': edad,
    })


@require_login
@require_POST
def change_password_view(request):
    usuario = Usuario.objects.filter(email=request.session.get('current_user')).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    try:
        data = json.loads(request.body or b'{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)

    current_password = data.get('currentPassword')
    new_password = data.get('newPassword')
    confirm_password = data.get('confirmPassword')
    if not all(isinstance(value, str) and value for value in (current_password, new_password, confirm_password)):
        return JsonResponse({'success': False, 'error': 'Completa todos los campos de contraseña.'}, status=400)
    if not usuario.check_password(current_password):
        return JsonResponse({'success': False, 'error': 'La contraseña actual es incorrecta.'}, status=400)
    if new_password != confirm_password:
        return JsonResponse({'success': False, 'error': 'Las nuevas contraseñas no coinciden.'}, status=400)
    if len(new_password) < 8:
        return JsonResponse({'success': False, 'error': 'La nueva contraseña debe tener al menos 8 caracteres.'}, status=400)
    if new_password == current_password:
        return JsonResponse({'success': False, 'error': 'La nueva contraseña debe ser distinta de la actual.'}, status=400)

    usuario.set_password(new_password)
    usuario.save(update_fields=['password'])
    return JsonResponse({'success': True})


@require_login
@require_POST
def update_security_questions(request):
    usuario = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
    ).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    try:
        data = json.loads(request.body or b'{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'success': False, 'error': 'La solicitud no contiene datos válidos.'}, status=400)
    if not isinstance(data, dict) or not isinstance(data.get('questions'), list):
        return JsonResponse({'success': False, 'error': 'La lista de preguntas no es válida.'}, status=400)

    submissions = data['questions']
    if len(submissions) < 2:
        return JsonResponse({'success': False, 'error': 'Configura al menos dos preguntas de seguridad.'}, status=400)

    predefined = dict(SECURITY_QUESTION_CHOICES)
    validated = []
    seen_questions = set()
    for submission in submissions:
        if not isinstance(submission, dict):
            return JsonResponse({'success': False, 'error': 'Cada pregunta debe tener una respuesta válida.'}, status=400)

        question_type = submission.get('type')
        if question_type == 'predefined':
            question = predefined.get(submission.get('key'))
            is_custom = False
        elif question_type == 'custom':
            question = submission.get('question')
            is_custom = True
            if not isinstance(question, str):
                question = ''
            question = ' '.join(question.split())
            if len(question) < 10:
                return JsonResponse({'success': False, 'error': 'Las preguntas personalizadas deben tener al menos 10 caracteres.'}, status=400)
        else:
            return JsonResponse({'success': False, 'error': 'Selecciona una pregunta de seguridad válida.'}, status=400)

        if not question or len(question) > 255:
            return JsonResponse({'success': False, 'error': 'La pregunta no es válida.'}, status=400)

        answer = submission.get('answer')
        if not isinstance(answer, str) or not SecurityQuestion.normalize(answer):
            return JsonResponse({'success': False, 'error': 'Todas las preguntas requieren una respuesta.'}, status=400)
        if len(answer) > 1024:
            return JsonResponse({'success': False, 'error': 'Las respuestas no pueden superar 1024 caracteres.'}, status=400)

        question_key = SecurityQuestion.normalize(question)
        if question_key in seen_questions:
            return JsonResponse({'success': False, 'error': 'No puedes configurar preguntas duplicadas.'}, status=400)
        seen_questions.add(question_key)
        validated.append((question, is_custom, answer))

    with transaction.atomic():
        SecurityQuestion.objects.filter(user=usuario).delete()
        for question, is_custom, answer in validated:
            security_question = SecurityQuestion(
                user=usuario,
                question=question,
                is_custom=is_custom,
            )
            security_question.set_answer(answer)
            security_question.save()

    logging.getLogger('nexorev.auth').info(
        'security_questions_updated user_id=%s question_count=%s',
        usuario.pk,
        len(validated),
    )
    return JsonResponse({
        'success': True,
        'message': 'Tus preguntas de seguridad se guardaron correctamente.',
        'question_count': len(validated),
    })


@require_login
@require_POST
def upload_profile_photo(request):
    usuario = Usuario.objects.filter(email=request.session.get('current_user')).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    form = FotoPerfilForm(request.POST, request.FILES)
    if not form.is_valid():
        error = form.errors.get('foto', ['Selecciona una imagen válida.'])[0]
        return JsonResponse({'success': False, 'error': error}, status=400)

    foto_anterior = usuario.foto_perfil
    try:
        usuario.foto_perfil = form.cleaned_data['foto']
        usuario.save(update_fields=['foto_perfil'])
        foto_url = usuario.foto_perfil.url
        if foto_anterior and foto_anterior.name != usuario.foto_perfil.name:
            foto_anterior.delete(save=False)
    except Exception:
        logger.exception('No se pudo guardar la foto de perfil del usuario %s', usuario.pk)
        return JsonResponse(
            {'success': False, 'error': 'No se pudo guardar la foto. Inténtalo nuevamente.'},
            status=500,
        )

    return JsonResponse({'success': True, 'foto_url': foto_url})


@require_login
@require_POST
def reset_profile_photo(request):
    usuario = Usuario.objects.filter(email=request.session.get('current_user')).first()
    if not usuario:
        return JsonResponse({'success': False, 'error': 'Usuario no encontrado.'}, status=404)

    foto_anterior = usuario.foto_perfil
    try:
        usuario.foto_perfil = None
        usuario.save(update_fields=['foto_perfil'])
        if foto_anterior:
            foto_anterior.delete(save=False)
    except Exception:
        logger.exception('No se pudo restablecer la foto de perfil del usuario %s', usuario.pk)
        return JsonResponse(
            {'success': False, 'error': 'No se pudo restablecer la foto. Inténtalo nuevamente.'},
            status=500,
        )

    return JsonResponse({'success': True})


@require_login
@require_POST
def upload_video_view(request):
    doctor = Usuario.objects.filter(
        email=request.session.get('current_user', ''),
        is_active=True,
        role=Usuario.ROLE_DOCTOR,
    ).first()
    if not doctor:
        return JsonResponse(
            {'success': False, 'error': 'Solo los médicos activos pueden subir videos.'},
            status=403,
        )

    form = VideoUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        error = form.errors.get('file', ['Revisa los datos del video.'])[0]
        return JsonResponse({'success': False, 'error': error}, status=400)
    video = form.save()
    hls_manifest = generate_hls(video)
    if hls_manifest:
        video.hls_manifest = hls_manifest
        video.save(update_fields=['hls_manifest'])
    return JsonResponse({
        'success': True,
        'video_id': video.pk,
        'catalog_video_id': f'local-{video.pk}',
        'adaptive_streaming': bool(hls_manifest),
    })

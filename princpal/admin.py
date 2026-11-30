from django.contrib import admin

from .models import (
    EjercicioPlantillaRutina,
    EjercicioRutinaAsignada,
    EvaluacionClinica,
    MedicionClinica,
    Metrica,
    ObjetivoTerapeutico,
    OcurrenciaRutina,
    Paciente,
    PlantillaRutina,
    RutinaAsignada,
    Sesion,
)


@admin.register(Metrica)
class MetricaAdmin(admin.ModelAdmin):
    readonly_fields = ('es_eva', 'creado_en')
    list_display = ('nombre', 'unidad', 'direccion_mejora', 'es_eva', 'creado_por')
    search_fields = ('nombre', 'unidad', 'creado_por__nombre')
    list_filter = ('direccion_mejora', 'es_eva')

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = list(super().get_readonly_fields(request, obj))
        if obj:
            readonly_fields.append('creado_por')
        return tuple(readonly_fields)


@admin.register(Paciente)
class PacienteAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'email', 'telefono', 'fecha_registro')
    search_fields = ('nombre', 'email', 'telefono')
    list_filter = ('fecha_registro',)


@admin.register(Sesion)
class SesionAdmin(admin.ModelAdmin):
    list_display = ('paciente', 'fecha', 'duracion_minutos', 'objetivo', 'estado')
    search_fields = ('paciente__nombre', 'objetivo')
    list_filter = ('estado', 'fecha')


class MedicionClinicaInline(admin.TabularInline):
    model = MedicionClinica
    extra = 0

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'metrica':
            kwargs['queryset'] = Metrica.objects.filter(
                es_eva=False,
            ).order_by('nombre', 'pk')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(EvaluacionClinica)
class EvaluacionClinicaAdmin(admin.ModelAdmin):
    fields = ('paciente', 'fecha', 'nivel_dolor')
    readonly_fields = ('fecha',)
    inlines = [MedicionClinicaInline]
    list_display = ('paciente', 'fecha', 'nivel_dolor')
    search_fields = ('paciente__nombre',)
    list_filter = ('fecha', 'nivel_dolor')


@admin.register(ObjetivoTerapeutico)
class ObjetivoTerapeuticoAdmin(admin.ModelAdmin):
    fields = ('paciente', 'nombre', 'metrica_catalogo', 'direccion', 'valor_objetivo', 'creado_en')
    readonly_fields = ('creado_en',)
    list_display = ('paciente', 'nombre', 'metrica_catalogo', 'valor_objetivo')
    search_fields = ('paciente__nombre', 'nombre', 'metrica_catalogo__nombre')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if db_field.name == 'metrica_catalogo':
            field.required = True
            field.queryset = Metrica.objects.order_by('nombre', 'pk')
        return field


@admin.register(RutinaAsignada)
class RutinaAsignadaAdmin(admin.ModelAdmin):
    list_display = ('paciente', 'titulo', 'fecha_programada', 'completada_en')
    search_fields = ('paciente__nombre', 'titulo')
    list_filter = ('fecha_programada', 'completada_en')


admin.site.register(PlantillaRutina)
admin.site.register(EjercicioPlantillaRutina)
admin.site.register(EjercicioRutinaAsignada)
admin.site.register(OcurrenciaRutina)

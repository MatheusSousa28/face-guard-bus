from django.contrib import admin

from .models import Aluno, TermoConsentimento


@admin.register(Aluno)
class AlunoAdmin(admin.ModelAdmin):
    # O vetor do rosto não aparece no admin: ninguém precisa vê-lo para operar o sistema.
    exclude = ('dados_faciais',)
    list_display = ('nome', 'responsavel', 'is_aprovado', 'deleted_at')
    search_fields = ('nome',)


@admin.register(TermoConsentimento)
class TermoConsentimentoAdmin(admin.ModelAdmin):
    """Só consulta: o termo é prova e não pode ser alterado fora do fluxo."""
    list_display = ('codigo', 'aluno_nome', 'situacao', 'versao', 'criado_em')
    list_filter = ('situacao', 'versao')
    search_fields = ('codigo', 'aluno_nome')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

from django.contrib import admin
from .models import (
    Localizacao, ParadaRota, ProgramacaoTransporte, Rota, RotaPlanejada,
    Veiculo, Viagem, VinculoTransporte,
)

admin.site.register(Rota)
admin.site.register(Localizacao)
admin.site.register(Veiculo)
admin.site.register(RotaPlanejada)
admin.site.register(ParadaRota)
admin.site.register(ProgramacaoTransporte)
admin.site.register(VinculoTransporte)
admin.site.register(Viagem)

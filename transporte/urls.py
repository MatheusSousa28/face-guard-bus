from django.urls import path
from . import views

urlpatterns = [
    path('iniciar-rota/', views.iniciar_rota, name='iniciar_rota'),
    path('finalizar_rota/', views.finalizar_rota, name='finalizar_rota'),
    path('rotas/<int:rota_id>/resolver-interrupcao/', views.resolver_rota_interrompida, name='resolver_rota_interrompida'),
    path('rotas/<int:rota_id>/confirmar-ciencia/', views.confirmar_ciencia_rota_encerrada, name='confirmar_ciencia_rota_encerrada'),
    path('api/gps/', views.receber_localizacao, name='api_gps'),
    
    path('mapa-unificado/', views.tela_mapa_unificado, name='mapa_unificado'),
    
    path('api/reconhecimento/', views.api_reconhecimento, name='api_reconhecimento'),
    path('catraca/', views.simulador_catraca, name='simulador_catraca'),
    path('api/mapa-unificado/', views.api_frota_mapa_unificada, name='api_mapa_unificado'),
    path('api/monitoramento/rotas/<int:rota_id>/posicao/', views.api_posicao_rota, name='api_posicao_rota'),
    path('api/monitoramento/rotas/<int:rota_id>/notificacao-vista/', views.marcar_notificacao_rota_vista, name='marcar_notificacao_rota_vista'),
    path('api/monitoramento/rotas/notificacoes-vistas/', views.marcar_notificacoes_rotas_vistas, name='marcar_notificacoes_rotas_vistas'),
    path('api/monitoramento/filtros/', views.api_filtros_monitoramento, name='api_filtros_monitoramento'),
    path('painel/veiculos/', views.painel_veiculos, name='painel_veiculos'),
    path('painel/veiculos/api/alunos/', views.api_alunos_para_veiculo, name='api_alunos_para_veiculo'),
    path('painel/veiculos/novo/', views.gerenciar_veiculo, name='novo_veiculo'),
    path('painel/veiculos/editar/<int:id>/', views.gerenciar_veiculo, name='editar_veiculo'),
    path('painel/veiculos/deletar/<int:id>/', views.deletar_veiculo, name='deletar_veiculo'),
]

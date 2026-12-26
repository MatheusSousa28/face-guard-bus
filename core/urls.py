from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from usuarios import views as usuarios_views
from alunos import views as alunos_views
from alunos import views_termos
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', RedirectView.as_view(pattern_name='home'), name='raiz'),

    path('login/', usuarios_views.login_view, name='login'),
    path('logout/', usuarios_views.logout_view, name='logout'),
    path('home/', usuarios_views.painel_home, name='home'),
    path('cadastro/', usuarios_views.cadastro_responsavel, name='cadastro'),
    
    path('privacidade/', views_termos.privacidade, name='privacidade'),

    path('alunos/', usuarios_views.meus_alunos, name='meus_alunos'),
    path('alunos/cadastrar/', views_termos.cadastro_aluno, name='cadastro_aluno'),
    path('alunos/cadastrar/<int:termo_id>/', alunos_views.cadastro_aluno_dados, name='cadastro_aluno_dados'),
    path('alunos/privacidade/', views_termos.privacidade_familia, name='privacidade_familia'),
    path('alunos/<int:aluno_id>/dados/', views_termos.dados_do_aluno, name='dados_do_aluno'),
    path('alunos/<int:aluno_id>/cancelar/', views_termos.cadastro_cancelar, name='cadastro_cancelar'),
    path('alunos/<int:aluno_id>/novo-termo/', views_termos.termo_renovar, name='termo_renovar'),
    path('alunos/termos/<int:termo_id>/', views_termos.termo_detalhe, name='termo_detalhe'),
    path('alunos/termos/<int:termo_id>/arquivo/<str:qual>/', views_termos.termo_arquivo, name='termo_arquivo'),
    path('alunos/termos/<int:termo_id>/devolver/', views_termos.termo_devolver, name='termo_devolver'),
    path('alunos/termos/<int:termo_id>/descartar/', views_termos.termo_descartar, name='termo_descartar'),
    path('alunos/termos/<int:termo_id>/revogar/', views_termos.termo_revogar, name='termo_revogar'),
    path('alunos/<int:aluno_id>/editar/', alunos_views.editar_aluno_responsavel, name='editar_aluno_responsavel'),

    path('transporte/', include('transporte.urls')),
    path('usuarios/', include('usuarios.urls')),
]

#necessario pro django exibir as imagens carregadas por usuarios
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

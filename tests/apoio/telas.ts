import { dados, type Conta } from './dados.ts';

/** Todas as telas de cada perfil. Tela nova entra aqui e passa a ser conferida na sanidade e no layout. */
export const TELAS: Partial<Record<Conta, () => Record<string, string>>> = {
  escola: () => {
    const { alunos, termos, programacoes, rotas, veiculos, responsaveis, motoristas } = dados();
    const gestao = '/transporte/painel/gestao';
    return {
      'Início': '/home/', 'Notificações': '/usuarios/notificacoes/', 'Meu perfil': '/usuarios/perfil/editar/',
      'Alterar senha': '/usuarios/perfil/alterar-senha/', 'Cadastros pendentes': '/usuarios/painel/aprovacoes/',
      'Responsáveis pendentes': '/usuarios/painel/aprovacoes/?categoria=responsavel',
      'Analisar aluno': `/usuarios/painel/aprovacoes/aluno/${alunos.pendente}/analisar/`,
      'Editar responsável pendente': `/usuarios/painel/aprovacoes/responsavel/${responsaveis.pendente}/editar/`,
      'Usuários: alunos': '/usuarios/painel/usuarios/?categoria=aluno', 'Usuários: responsáveis': '/usuarios/painel/usuarios/?categoria=responsavel',
      'Usuários: motoristas': '/usuarios/painel/usuarios/?categoria=motorista', 'Usuários: instituição': '/usuarios/painel/usuarios/?categoria=instituicao',
      'Auditoria': '/usuarios/painel/usuarios/?categoria=auditoria', 'Novo responsável': '/usuarios/painel/usuarios/responsavel/novo/',
      'Editar motorista': `/usuarios/painel/usuarios/motorista/${motoristas.parado}/editar/`, 'Redefinir senha': `/usuarios/painel/usuarios/motorista/${motoristas.parado}/senha/`,
      'Editar aluno': `/usuarios/painel/usuarios/aluno/${alunos.bruno}/editar/`, 'Cadastrar aluno': '/alunos/cadastrar/',
      'Dados da instituição': '/usuarios/painel/instituicao/', 'Termos': '/usuarios/painel/instituicao/termos/', 'Termo': `/alunos/termos/${termos.ana}/`,
      'Mapa': '/transporte/mapa-unificado/', 'Revisões': '/transporte/revisoes/', 'Veículos': '/transporte/painel/veiculos/',
      'Novo veículo': '/transporte/painel/veiculos/novo/', 'Editar veículo': `/transporte/painel/veiculos/editar/${veiculos.ida}/`,
      'Gestão do transporte': `${gestao}/`, 'Novo trajeto': `${gestao}/rotas/nova/`, 'Editar trajeto': `${gestao}/rotas/${rotas.ida}/editar/`,
      'Nova programação': `${gestao}/programacoes/nova/`, 'Programação': `${gestao}/programacoes/${programacoes.ida}/`,
      'Editar programação': `${gestao}/programacoes/${programacoes.ida}/editar/`, 'Migrar reservas': `${gestao}/programacoes/${programacoes.ida}/migrar/`,
      'Reservas do aluno': `${gestao}/alunos/${alunos.bruno}/reservas/`, 'Viagem extra': `${gestao}/viagens/extra/nova/`,
      'Local da escola': `${gestao}/local-escola/`, 'Escala': '/transporte/escala/',
    };
  },
  familia: () => ({
    'Início': '/home/', 'Meus alunos': '/alunos/', 'Cadastrar aluno': '/alunos/cadastrar/', 'Editar aluno': `/alunos/${dados().alunos.bruno}/editar/`,
    'Privacidade dos alunos': '/alunos/privacidade/', 'Termo': `/alunos/termos/${dados().termos.ana}/`, 'Agenda': '/transporte/agenda/',
    'Mapa': '/transporte/mapa-unificado/', 'Notificações': '/usuarios/notificacoes/', 'Meu perfil': '/usuarios/perfil/editar/', 'Alterar senha': '/usuarios/perfil/alterar-senha/',
  }),
  motoristaParado: () => ({
    'Início': '/home/', 'Escala': '/transporte/escala/', 'Ocorrências': '/transporte/motorista/ocorrencias/',
    'Notificações': '/usuarios/notificacoes/', 'Meu perfil': '/usuarios/perfil/editar/', 'Alterar senha': '/usuarios/perfil/alterar-senha/',
  }),
};
export const PUBLICAS = { 'Entrar': '/login/', 'Criar conta': '/cadastro/', 'Aviso de privacidade': '/privacidade/' };

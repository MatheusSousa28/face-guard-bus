"""PDFs do consentimento: o termo para assinar e o relatório de dados do aluno."""

from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image as ImagemPdf
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

AZUL = colors.HexColor('#1d4ed8')
CINZA = colors.HexColor('#4b5563')
FUNDO = colors.HexColor('#eff6ff')

TITULO = ParagraphStyle('titulo', fontName='Helvetica-Bold', fontSize=11.5, leading=14, alignment=TA_CENTER, spaceAfter=2.5 * mm)
SECAO = ParagraphStyle('secao', fontName='Helvetica-Bold', fontSize=9.5, leading=12, textColor=AZUL, spaceBefore=1.8 * mm, spaceAfter=0.6 * mm)
TEXTO = ParagraphStyle('texto', fontName='Helvetica', fontSize=9, leading=11.3, alignment=TA_JUSTIFY, spaceAfter=0.9 * mm)
CAMPO = ParagraphStyle('campo', fontName='Helvetica', fontSize=9, leading=12)
CENTRO = ParagraphStyle('centro', fontName='Helvetica', fontSize=8.5, leading=11, alignment=TA_CENTER)


def _p(texto, estilo=TEXTO):
    return Paragraph(texto, estilo)


def _logo(dados):
    """Logo da instituição, ou None: um arquivo ausente não pode impedir o termo."""
    if not dados.logo:
        return None
    try:
        with dados.logo.open('rb') as arquivo:
            conteudo = BytesIO(arquivo.read())
        largura, altura = ImageReader(conteudo).getSize()
        escala = min(38 * mm / largura, 18 * mm / altura)
        conteudo.seek(0)
        return ImagemPdf(conteudo, largura * escala, altura * escala, mask='auto')
    except Exception:
        return None


def _cabecalho(dados):
    texto = _p(
        f'<b>{escape(dados.nome)}</b><br/>{escape(dados.razao_social)} · CNPJ {escape(dados.cnpj_formatado)}<br/>'
        f'{escape(dados.endereco)} · {escape(dados.cidade)}/{escape(dados.uf)}<br/>'
        f'{escape(dados.telefone)} · {escape(dados.email)}', CAMPO,
    )
    logo = _logo(dados)
    tabela = Table([[logo, texto]] if logo else [[texto]], colWidths=[42 * mm, 132 * mm] if logo else [174 * mm])
    tabela.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LINEBELOW', (0, 0), (-1, -1), 1, AZUL),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6), ('LEFTPADDING', (0, 0), (-1, -1), 0),
    ]))
    return tabela


def _montar(historia, titulo, rodape, demonstracao):
    """Gera o PDF. ``invariant`` deixa o arquivo idêntico para os mesmos dados."""
    def pagina(tela, documento):
        tela.saveState()
        if demonstracao:
            tela.setFillColor(colors.HexColor('#fef3c7'))
            tela.rect(0, A4[1] - 9 * mm, A4[0], 9 * mm, stroke=0, fill=1)
            tela.setFillColor(colors.HexColor('#92400e'))
            tela.setFont('Helvetica-Bold', 8.5)
            tela.drawCentredString(A4[0] / 2, A4[1] - 6 * mm, 'DOCUMENTO DE DEMONSTRAÇÃO, SEM VALIDADE JURÍDICA')
        tela.setFillColor(CINZA)
        tela.setFont('Helvetica', 7.5)
        tela.drawString(18 * mm, 9 * mm, rodape)
        tela.drawRightString(A4[0] - 18 * mm, 9 * mm, f'Página {documento.page}')
        tela.restoreState()

    saida = BytesIO()
    documento = SimpleDocTemplate(
        saida, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=13 * mm, bottomMargin=13 * mm,
        title=titulo, author='FaceGuard Bus', invariant=1,
    )
    documento.build(historia, onFirstPage=pagina, onLaterPages=pagina)
    return saida.getvalue()


def _assinatura(nome, papel, ficticia):
    linha = '<i>Assinatura fictícia</i>' if ficticia else '&nbsp;'
    return _p(f'{linha}<br/>______________________________________<br/><b>{escape(nome)}</b><br/>{escape(papel)}', CENTRO)


def gerar_termo(termo, dados, ficticias=(), demonstracao=None):
    """O termo já preenchido. ``ficticias`` diz quem "assinou" nos dados de demonstração."""
    if demonstracao is None:
        demonstracao = settings.TERMOS_DEMONSTRACAO or termo.demonstracao
    adulto = termo.titular_adulto
    nascimento = f'{termo.aluno_nascimento:%d/%m/%Y}'
    aluno, responsavel = escape(termo.aluno_nome), escape(termo.responsavel_nome)
    dono = 'meus dados' if adulto else 'os dados do aluno'
    partes = [
        _cabecalho(dados), Spacer(1, 4 * mm),
        _p('TERMO DE CONSENTIMENTO PARA USO DE DADOS PESSOAIS E BIOMETRIA FACIAL', TITULO),
    ]
    quadro = Table([
        [_p(f'<b>Aluno:</b> {aluno}', CAMPO), _p(f'<b>Nascimento:</b> {nascimento}', CAMPO)],
        [_p(f'<b>Responsável:</b> {responsavel}', CAMPO), _p(f'<b>CPF:</b> {termo.cpf_formatado}', CAMPO)],
        [_p(f'<b>Vínculo:</b> {termo.get_vinculo_display()}', CAMPO), _p(f'<b>Termo:</b> {termo.codigo} · versão {termo.versao}', CAMPO)],
    ], colWidths=[104 * mm, 70 * mm])
    quadro.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#bfdbfe')), ('BACKGROUND', (0, 0), (-1, -1), FUNDO),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    partes.append(quadro)

    contato = f'{escape(dados.privacidade_nome)}, {escape(dados.privacidade_email)}'
    secoes = [
        ('1. Quem é responsável pelos dados', [
            f'{escape(dados.razao_social)}, CNPJ {escape(dados.cnpj_formatado)}, decide como os dados são usados (controladora). '
            f'Dúvidas e pedidos sobre privacidade: {contato}.']),
        ('2. Quais dados são usados', [
            '<b>Do aluno:</b> nome, data de nascimento, turno, foto de perfil, pontos e horários de embarque e desembarque, '
            'registros das viagens e <b>dados biométricos do rosto</b> (uma sequência de números calculada a partir da imagem). '
            '<b>Do responsável:</b> nome, CPF, e-mail e foto.',
            'A imagem usada na captura do rosto não é guardada, nem no cadastro nem na câmera do ônibus. '
            'Os números do rosto ficam cifrados.']),
        ('3. Para que são usados', [
            'Somente para identificar o aluno no embarque e no desembarque, organizar o transporte escolar, informar a família e '
            'zelar pela segurança do aluno. Os dados não são vendidos, não servem para publicidade e não são usados para outro fim.']),
        ('4. Com quem são compartilhados', [
            'Com o motorista da viagem, no que for necessário ao transporte, e com fornecedores de tecnologia que guardam e processam os dados: '
            'Supabase (banco de dados e arquivos) e Hugging Face (hospedagem do sistema). Os mapas usam serviços externos '
            '(CARTO, Esri e OpenStreetMap), que não recebem o nome nem o rosto do aluno. '
            'Parte desse tratamento pode ocorrer fora do Brasil.']),
        ('5. Por quanto tempo ficam guardados', [
            'Rosto e foto: até o fim do cadastro ou a revogação, quando são apagados. Histórico de viagens: até 1 ano depois disso. '
            'Este termo: até 5 anos depois disso, como prova do consentimento.']),
        ('6. Direitos e como revogar', [
            f'É possível, a qualquer momento e sem custo, confirmar o uso e acessar {dono}, corrigir, pedir cópia ou eliminação, saber com quem '
            'foram compartilhados e <b>revogar este consentimento</b>. Basta usar a tela Privacidade do sistema ou falar com o contato do item 1. '
            'Também é possível reclamar à Autoridade Nacional de Proteção de Dados (ANPD).',
            'A revogação não invalida o que foi feito antes dela.']),
    ]
    for titulo, paragrafos in secoes:
        partes.append(KeepTogether([_p(titulo, SECAO), *[_p(texto) for texto in paragrafos]]))

    if adulto:
        autorizacao = (
            f'Eu, <b>{aluno}</b>, maior de 18 anos, li este termo e <b>autorizo, de forma específica, a coleta e o uso dos meus dados '
            f'biométricos do rosto</b> para o meu reconhecimento no embarque e no desembarque do transporte escolar, além dos demais '
            f'dados do item 2. Autorizo também que <b>{responsavel}</b> acompanhe minhas viagens pelo sistema.'
        )
    else:
        autorizacao = (
            f'Eu, <b>{responsavel}</b>, na condição de responsável legal, li este termo e <b>autorizo, de forma específica, a coleta e o uso dos '
            f'dados biométricos do rosto</b> de <b>{aluno}</b> para o seu reconhecimento no embarque e no desembarque do transporte escolar, '
            'além dos demais dados do item 2.'
        )
    destaque = Table([[[
        _p('AUTORIZAÇÃO ESPECÍFICA PARA BIOMETRIA FACIAL', ParagraphStyle('d', parent=SECAO, spaceBefore=0)),
        _p(autorizacao),
        _p('<b>Aviso:</b> o reconhecimento facial é condição para usar este sistema de transporte. Sem esta autorização, '
           'ou depois de revogada, o cadastro do aluno não é feito ou é encerrado.'),
    ]]], colWidths=[174 * mm])
    destaque.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 1.4, AZUL), ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    if adulto:
        quem, papel = termo.aluno_nome, 'Aluno, titular dos dados'
    else:
        quem, papel = termo.responsavel_nome, f'Responsável legal · CPF {termo.cpf_formatado}'
    assinaturas = Table([[
        _assinatura(quem, papel, 'responsavel' in ficticias),
        _assinatura(dados.assinante_nome, f'{dados.assinante_cargo}, pela instituição', 'instituicao' in ficticias),
    ]], colWidths=[87 * mm, 87 * mm])
    partes.append(KeepTogether([
        Spacer(1, 3 * mm), destaque, Spacer(1, 4 * mm),
        _p(f'{escape(dados.cidade)}/{escape(dados.uf)}, ______ de ____________________ de ________.', CENTRO),
        Spacer(1, 7 * mm), assinaturas,
        Spacer(1, 3 * mm),
        _p('Base legal: Lei nº 13.709/2018 (LGPD), arts. 7º, I; 8º; 9º; 11, I; 14 e 18.',
           ParagraphStyle('base', parent=CENTRO, textColor=CINZA, fontSize=7.5)),
    ]))
    return _montar(partes, f'Termo de consentimento {termo.codigo}', f'{termo.codigo} · versão {termo.versao}', demonstracao)


def _tabela(linhas, larguras, cabecalho=True):
    t = Table([[_p(escape(str(c)), CAMPO) for c in linha] for linha in linhas], colWidths=[l * mm for l in larguras], repeatRows=int(cabecalho))
    estilo = [('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#d1d5db')), ('VALIGN', (0, 0), (-1, -1), 'TOP')]
    if cabecalho:
        estilo.append(('BACKGROUND', (0, 0), (-1, 0), FUNDO))
    t.setStyle(TableStyle(estilo))
    return t


def gerar_relatorio_perfil(nome, dados, fatos, secoes):
    """Cópia dos dados de responsável, motorista ou instituição (LGPD, art. 18, II)."""
    partes = [
        _cabecalho(dados), Spacer(1, 4 * mm), _p('MEUS DADOS PESSOAIS', TITULO),
        _p(f'Relatório gerado em {timezone.localtime():%d/%m/%Y às %H:%M}, a pedido da própria pessoa.', CENTRO),
        _p('Cadastro', SECAO), _tabela(fatos, (60, 114), cabecalho=False),
    ]
    for titulo, cabecalho, larguras, linhas, aviso in secoes:
        partes += [_p(titulo, SECAO), _tabela([cabecalho, *linhas], larguras) if linhas else _p('Nenhum registro.')]
        if aviso:
            partes.append(_p(aviso))
    return _montar(partes, f'Dados pessoais de {nome}', 'FaceGuard Bus · Relatório de dados pessoais', settings.TERMOS_DEMONSTRACAO)


def gerar_relatorio(aluno, dados, reservas, eventos, termos):
    """Tudo o que o sistema guarda do aluno, em linguagem simples (LGPD, arts. 18 e 19)."""
    agora = timezone.localtime()
    fatos = [
        ('Nome', aluno.nome), ('Data de nascimento', f'{aluno.data_nascimento:%d/%m/%Y}'),
        ('Turno', aluno.get_turno_estudo_display() if aluno.turno_estudo else 'Não informado'),
        ('Responsável', aluno.responsavel.usuario.get_full_name()),
        ('Foto de perfil', 'Guardada' if aluno.foto_perfil else 'Não há'),
        ('Dados do rosto', 'Guardados de forma cifrada, só para o reconhecimento' if aluno.dados_faciais else 'Não há'),
        ('Situação do cadastro', 'Aprovado' if aluno.is_aprovado else 'Aguardando aprovação'),
    ]

    partes = [
        _cabecalho(dados), Spacer(1, 4 * mm), _p('DADOS PESSOAIS DO ALUNO', TITULO),
        _p(f'Relatório gerado em {agora:%d/%m/%Y às %H:%M}, a pedido do responsável.', CENTRO), Spacer(1, 3 * mm),
        _p('Cadastro', SECAO), _tabela(fatos, (50, 124), cabecalho=False),
        _p('Termos de consentimento', SECAO),
        _tabela([('Código', 'Versão', 'Situação', 'Criado em'), *termos], (45, 25, 60, 44)) if termos else _p('Nenhum termo registrado.'),
        _p('Reservas de transporte ativas', SECAO),
        _tabela([('Dia', 'Linha', 'Embarque', 'Desembarque'), *reservas], (24, 50, 50, 50)) if reservas else _p('Nenhuma reserva ativa.'),
        _p('Histórico de embarques e desembarques', SECAO),
        _tabela([('Data e hora', 'Registro', 'Linha'), *eventos], (42, 42, 90)) if eventos else _p('Nenhum registro.'),
    ]
    return _montar(partes, f'Dados pessoais de {aluno.nome}', 'FaceGuard Bus · Relatório de dados pessoais', settings.TERMOS_DEMONSTRACAO)

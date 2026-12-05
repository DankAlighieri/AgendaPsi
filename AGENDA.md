# Agenda e cadastro de consultas

A tabela `Agenda` representa horários de início oferecidos por cada psicólogo.
Cada par de profissional e data/hora é único.

## Executar

Requer Python 3.12 ou superior. No Windows, o script cria o ambiente virtual em
`.venv`, instala as dependências e aplica as migrações:

```powershell
.\scripts\bootstrap.ps1
```

Se o PowerShell bloquear a execução de scripts:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

Depois, inicie o servidor:

```powershell
.\.venv\Scripts\python.exe manage.py runserver
```

Os demais comandos `python` deste documento usam o mesmo interpretador do
`.venv`. Sem o script, instale com `pip install -r requirements.txt` e rode
`python manage.py migrate`.

1. Cadastre um profissional em `/cadastroProfissional/`, informe o código
   recebido por e-mail (no desenvolvimento ele aparece no terminal do servidor)
   e entre em `/login/`.
2. Cadastre os pacientes em `/cadastroPaciente`.
3. Em **Cadastrar nova consulta**, selecione o paciente e um horário livre.
4. A página inicial e `/agenda/` mostram os horários livres e ocupados.

## Aplicações

O projeto tem três aplicações próprias (requisito RO08); `main` é só a
configuração.

| Aplicação | Conteúdo |
| --- | --- |
| `agenda` | Domínio: pacientes, horários, consultas, registro clínico e tratamentos. Guarda **todos os modelos**, inclusive `Profissional` e `CadastroPendente`, e o decorator `profissional_required` (`agenda/decorators.py`). |
| `contas` | Conta do profissional: cadastro com confirmação de e-mail (`contas/cadastro.py`), login, logout, recuperação de senha e edição de perfil. Não tem modelos nem migrações. |
| `integracoes` | Integrações externas. Atualmente concentra o OAuth do Google Calendar, as views de conectar/callback/desconectar e o modelo `GoogleCredencial`, com migration própria. |

`contas` e `integracoes` dependem de `agenda` para o profissional e o decorator
de acesso; `agenda` não importa essas aplicações. A ligação inversa de `agenda`
para `contas` é só por nome de URL (`login`, `logout`,
`updatePerfilProfissional`), sem namespace, com os mesmos caminhos de antes da
separação. Os templates de `contas` ficam em `contas/templates/contas/`, para
não colidir com os da `agenda`.

## Interface

As telas usam `django.contrib.humanize` (requisito RO07, junto com o framework
de mensagens e a paginação):

| Tela | Exibição |
| --- | --- |
| Agenda: título de cada dia | "hoje", "amanhã" ou "ontem"; os demais dias continuam como "Segunda-feira, 07/12" |
| Agenda e ficha: data da consulta | "hoje às 14:00", "amanhã às 09:00"; os demais dias continuam como "07/12/2026 às 14:00" |
| Ficha: observações | tempo relativo ("5 minutos atrás"), com a data completa no `title` (ao passar o mouse) |
| Lista de pacientes: total | separador de milhar ("1.234") |

A humanização complementa a data, sem escondê-la. Campos de formulário, as
telas de horários e as datas de nascimento continuam com a data exata.

## Banco de dados

O projeto usa PostgreSQL (requisito RO06). A conexão vem da variável
`DATABASE_URL`, no formato
`postgresql://usuario:senha@host:porta/banco?sslmode=require`. Sem ela, o Django
cai para um `db.sqlite3` local, apenas para quem não tem o PostgreSQL à mão: os
testes de concorrência (`AgendamentoConcorrenteTests` e
`RemarcacaoConcorrenteTests`) só rodam no PostgreSQL.

Banco local com Docker (o Docker Desktop precisa estar aberto):

```powershell
docker compose up -d db
$env:DATABASE_URL = "postgresql://agendapsi:agendapsi_dev@127.0.0.1:5434/agendapsi"
.\venv\Scripts\python.exe manage.py migrate
```

Rodar os testes no PostgreSQL (com `DATABASE_URL` definida na sessão):

```powershell
.\venv\Scripts\python.exe manage.py test agenda contas
```

A VM do Vagrant continua em SQLite, pois o `scripts/bootstrap.sh` não configura
o PostgreSQL. No Render, defina `DATABASE_URL` (URL interna do banco) no
serviço web.

Para recriar dados fictícios em um banco novo:
`manage.py popular_banco --senha "defina-uma-senha"`.

## Confirmação de e-mail no cadastro

Enviar o formulário de cadastro não cria a conta. Os dados ficam em
`CadastroPendente` (senha e código só como hash), um código de 6 dígitos é
enviado e a conta nasce quando ele é informado em
`/cadastroProfissional/confirmar/`. A regra fica em `contas/cadastro.py`:

- o código vale 10 minutos e aceita até 5 tentativas;
- **Reenviar código** gera outro e invalida o anterior, com intervalo mínimo de
  1 minuto e até 5 envios por e-mail por hora;
- o cadastro pendente vale 1 hora e só pode ser confirmado no navegador que o
  enviou;
- se o envio falhar, a tela avisa e nenhuma conta é criada;
- profissionais já existentes não precisam confirmar.

### Envio de e-mail

Sem `SMTP_HOST`, o e-mail é impresso no terminal. Para enviar de verdade, defina
as variáveis abaixo. Localmente, copie `.env.example` para `.env` (ignorado pelo
git) e preencha; o `settings.py` lê esse arquivo, e variáveis já definidas no
ambiente têm prioridade. Na hospedagem, defina-as no painel do serviço.

Com Gmail: ative a verificação em duas etapas, gere uma senha de app em
<https://myaccount.google.com/apppasswords> e use-a em `SMTP_PASSWORD`
(`SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER` e
`DEFAULT_FROM_EMAIL` com o mesmo endereço Gmail).

| Variável | Uso |
| --- | --- |
| `SMTP_HOST` | Servidor SMTP |
| `SMTP_PORT` | Padrão `587` (STARTTLS); `465` usa SSL |
| `SMTP_USER` e `SMTP_PASSWORD` | Credenciais, nunca versionadas |
| `DEFAULT_FROM_EMAIL` | Remetente |

Para testar: `python manage.py sendtestemail destino@exemplo.com`.

## Recuperação de senha

O link "Esqueci minha senha", na tela de login, leva ao pedido de redefinição.
São as views do Django, na aplicação `contas`, com os nomes de rota padrão:

| Caminho | Nome | Tela |
| --- | --- | --- |
| `/senha/recuperar/` | `password_reset` | Pedido: informa o e-mail |
| `/senha/recuperar/enviado/` | `password_reset_done` | "Se o e-mail estiver cadastrado, enviaremos um link." |
| `/senha/redefinir/<uid>/<token>/` | `password_reset_confirm` | Nova senha e confirmação |

- A resposta ao pedido é sempre a mesma mensagem genérica, exista ou não a
  conta. Assim, a tela não revela quais e-mails estão cadastrados.
- Só usuários **com profissional** recebem o link; um superusuário do Admin não
  é recuperado por aqui. O e-mail é comparado sem diferenciar maiúsculas.
- Contas sem senha utilizável também recebem o link: abrir o e-mail comprova a
  posse da conta.
- O link vale **1 hora** (`PASSWORD_RESET_TIMEOUT`) e só pode ser usado uma vez.
  Link expirado, usado ou adulterado mostra a explicação e oferece um novo
  pedido.
- A nova senha passa pelos mesmos validadores do cadastro
  (`AUTH_PASSWORD_VALIDATORS`). Depois da troca, o profissional vai para o
  login com "Senha redefinida. Entre com a nova senha.", e as sessões abertas
  em outros navegadores deixam de valer.
- Se o envio do e-mail falhar, a resposta não muda. O log registra só o id do
  usuário e o tipo do erro, sem destinatário, link ou traceback.
- Não há limite de pedidos por e-mail ou IP (risco conhecido).

O link usa o host da requisição, que o `ALLOWED_HOSTS` restringe. Em produção,
ele precisa ter o domínio real.

## Acesso e isolamento

Cada `Profissional` tem obrigatoriamente um `User`; o e-mail em minúsculas é o
`username`. As páginas do profissional usam `@profissional_required`, e o dono
dos dados vem sempre da sessão (`request.profissional`). Nenhuma URL ou
formulário aceita `profissional_id`.

O e-mail e o telefone podem ser alterados em `/updatePerfil`; o e-mail de login
acompanha a mudança. O CRP não é editável. No cadastro, todo caractere que não
for dígito é removido; o resultado precisa ter 2 dígitos de região e 4 a 6 de
registro. A região aceita qualquer valor de dois dígitos.

A migração `0012` aplica a mesma normalização aos CRPs antigos. Se o resultado
ficar com tamanho inválido ou gerar duplicidade, a migração para e informa os
IDs que precisam ser corrigidos antes de continuar.

Toda página nova com dados do profissional precisa de um teste de acesso
cruzado: criar dois profissionais com `User` e verificar que um não lê nem
altera os dados do outro (veja `IsolamentoTests` em `agenda/tests.py`). Rotas
que recebam o id de um registro devem filtrar pelo profissional da sessão e
responder 404 para registro alheio.

Para uma rota de detalhe, aplique a restrição de proprietário antes de buscar
pelo identificador. Por exemplo, para uma consulta:

```python
consulta = get_object_or_404(
    Consulta.objects.filter(paciente__profissional=request.profissional),
    pk=consulta_id,
)
```

O mesmo teste deve solicitar um registro alheio e um identificador inexistente,
confirmando `404` em ambos os casos. Assim, a resposta não revela se o registro
existe para outro profissional. Atualmente, o projeto não possui rotas de
detalhe que recebam IDs; aplique esse padrão quando uma história criar uma.

### Profissionais antigos

A migração `0010` cria um usuário para cada profissional que não tinha, sem
senha utilizável. Para liberar o acesso, defina a senha (o usuário é o e-mail):

```powershell
python manage.py changepassword email@exemplo.com
```

## Pacientes

Só nome e telefone são obrigatórios. CPF, e-mail e data de nascimento são
opcionais, mas validados quando informados. O telefone precisa de DDD.

Depois de salvar, o cadastro de paciente (`/cadastroPaciente`), a edição de
paciente (`/pacientes/<id>/editar/`) e o cadastro de tratamento
(`/tratamentos/novo/`) redirecionam para a ficha do paciente envolvido, com a
mensagem de sucesso. Formulário inválido não redireciona: a página é exibida de
novo com os erros.

## Exclusão e inativação de pacientes

Em **Meus pacientes**, **Excluir** abre `/pacientes/<id>/excluir/`. O `GET`
só mostra a confirmação; o `POST` exclui. A regra fica em
`agenda.services.excluir_paciente`:

- tratamentos (e seus objetivos), observações e atividades são registros
  clínicos: se houver algum, nada é apagado e a resposta é `409`;
- sem registro clínico, o paciente e suas consultas são apagados;
- verificação e exclusão ficam na mesma transação; as chaves `PROTECT` barram um
  registro criado durante a operação;
- cada consulta que pode existir no Google fica com um `DELETE_EVENT` na outbox,
  que permanece sem vínculo com a consulta. O `payload` leva `google_event_id` e
  `profissional_id`;
- excluir pelo Admin respeita o bloqueio clínico, mas não ajusta a outbox.

A tela também oferece **Inativar paciente**
(`POST /pacientes/<id>/inativar/`). O paciente inativo continua na lista com o
histórico, mas não aparece para novas consultas nem novos tratamentos. A regra
fica em `agenda.services.inativar_paciente`:

- as consultas futuras agendadas são canceladas na mesma transação, com as regras
  de [Cancelamento](#cancelamento); passadas e realizadas não mudam;
- consultas de paciente inativo não podem ser remarcadas;
- a reativação é feita pelo Admin e não restaura as consultas canceladas;
- inativar pelo Admin não cancela consultas.

## Tratamentos

Na ficha do paciente, cada tratamento ativo oferece **Editar**, **Encerrar** e
**Objetivos**. As regras ficam em `agenda/services.py`:

- a edição (`/tratamentos/<id>/editar/`) muda data de início, fim previsto,
  frequência e objetivo geral; o paciente não muda;
- o encerramento (`POST /tratamentos/<id>/encerrar/`) pede confirmação, nada
  apaga e não tem reativação; repeti-lo não gera erro;
- tratamento encerrado e seus objetivos são somente leitura; envios são
  recusados com `409`;
- `Tratamento.versao` aumenta a cada alteração; um formulário aberto com a
  versão antiga é recusado com `409`;
- paciente inativo pode ter o tratamento editado ou encerrado, e inativar o
  paciente não encerra tratamentos;
- no Admin, `ativo` não pode ser alterado em tratamento encerrado, nem seus
  objetivos. Os demais campos do tratamento seguem editáveis.

### Auditoria

Edição e encerramento criam um `RegistroAuditoria` na mesma transação, com
profissional, tratamento, ação, nomes dos campos alterados, horário UTC e
`correlation_id`, sem valores. Se a gravação falhar, nada é alterado e a resposta
é `503`. A trilha não pode ser alterada nem apagada pela aplicação; no
PostgreSQL, um gatilho também barra `UPDATE` e `DELETE`.

Alterações pelo Admin, criação de tratamento, objetivos e leituras destas telas
ainda não entram nessa trilha.

## Horários

A grade padrão é criada automaticamente para os próximos 30 dias, de segunda a
sexta, com início às 8h, 9h, 10h, 11h, 14h, 15h, 16h e 17h. A janela avança
conforme a data atual.

Em **Cadastrar horários na agenda**, o profissional acrescenta horários em
qualquer dia e hora futuros, um a um ou em lote semanal (até 52 semanas):

- um horário gerado pela grade não conta como conflito: o cadastro o assume;
- um horário já cadastrado manualmente ou por lote é conflito;
- o lote é tudo ou nada e lista as datas em conflito;
- reenviar o mesmo lote não duplica horários.
- horários livres podem ser removidos; a operação é restrita ao profissional
  autenticado e não remove horários vinculados a consultas;
- a remoção fica em uma página própria, **Remover horário na agenda**;
- horários removidos são suprimidos da grade automática. Se cadastrados
  novamente pelo profissional, a supressão é liberada.

O sistema não registra a duração de cada horário e só impede dois inícios iguais.
Horários manuais próximos (por exemplo, 8h e 8h30) podem se sobrepor.

## Consultas

O formulário lista os pacientes do profissional e todos os horários futuros sem
consulta ativa. A consulta salva referencia o horário da agenda. A ocupação é
calculada a partir das consultas, sem campo booleano separado. Uma restrição no
banco impede duas consultas não canceladas no mesmo horário. Consultas antigas,
sem vínculo com `Agenda`, também bloqueiam seu horário. Cancelar uma consulta
pelo fluxo do profissional mantém `data_hora` no histórico e libera o vínculo
com `Agenda`. O horário pode então ser removido, desde que nenhuma outra
consulta ainda esteja vinculada.

Os horários usam `America/Sao_Paulo`.

## Remarcação

Na tabela **Consultas** da agenda, **Remarcar** abre
`/consultas/<id>/remarcar/`. A regra fica em
`agenda.services.remarcar_consulta`:

- só consultas agendadas podem ser remarcadas, para um horário futuro e livre do
  mesmo profissional;
- a consulta é a mesma (mesmo `google_event_id`); mudam o horário e a data, e o
  horário antigo fica livre;
- `Consulta.versao` aumenta a cada troca; um formulário aberto com a versão
  antiga é recusado;
- os dois horários são bloqueados em ordem de id, na mesma transação;
- um evento `UPDATE_EVENT` é gravado na outbox com a nova versão. Quem processar
  a fila deve aplicar os eventos de cada consulta em ordem de versão e criar o
  evento no Google se ele ainda não existir.

## Realização e registro clínico

Na agenda, **Marcar realizada** muda uma consulta de `AGENDADA` para
`REALIZADA`. A operação é idempotente: repetir a marcação não altera o histórico
nem gera erro. Consultas canceladas não podem ser realizadas. A mudança usa uma
atualização condicional por status, então uma realização e um cancelamento
simultâneos têm um único vencedor.

Após a realização, a ficha do paciente permite registrar atividades e
observações para aquela consulta. O servidor valida o status novamente dentro
de uma transação e bloqueia a consulta durante o registro; consultas agendadas
ou canceladas não aceitam novos registros clínicos.

## Cancelamento

Na tabela **Consultas** da agenda, **Cancelar** pede confirmação e envia um
`POST` para `/consultas/<id>/cancelar/`. A regra fica em
`agenda.services.cancelar_consulta`:

- só consultas agendadas são canceladas; repetir o cancelamento não gera erro;
- a consulta nunca é apagada: o status muda para `CANCELADA`, `versao` aumenta e
  o horário fica livre, na mesma transação; `data_hora` é preservada e `agenda`
  fica sem vínculo;
- os eventos pendentes da consulta passam a `ANULADO`;
- se nenhum evento teve tentativa de envio, a criação e a exclusão se anulam. Nos
  demais casos, um `DELETE_EVENT` é gravado na outbox;
- cancelar pelo Admin não ajusta a outbox.

Quem processar a fila deve, para cada evento:

1. bloquear a linha, incrementar `tentativas` e confirmar a transação **antes**
   de chamar o Google;
2. bloquear a linha de novo, ignorar o evento se ele estiver `ANULADO` e manter
   o bloqueio durante o envio;
3. tratar a exclusão de um evento inexistente como sucesso.

Um `CREATE_EVENT` ou `UPDATE_EVENT` sem consulta (apagada) não deve ser enviado.

O cancelamento entende `tentativas == 0` como "nada foi enviado". Se o
processador chamar o Google antes de salvar a tentativa e cair, o evento ficará
no Google sem que o cancelamento peça a exclusão.

## Observações de consulta

Na ficha do paciente, cada consulta **realizada** oferece **Adicionar
observação** (`/consultas/<id>/observacoes/nova/`). O `GET` mostra o
formulário; o `POST` inclui. A regra fica em
`agenda.services.registrar_observacao`:

- o tipo é **Problema relatado**, **Evolução** ou **Outro**; qualquer outro
  valor é recusado com erro de validação, assim como texto vazio ou acima de
  5000 caracteres;
- a consulta é buscada só entre as do profissional da sessão: alheia ou
  inexistente responde `404`, igual. Nenhuma URL ou formulário aceita
  `profissional_id`;
- a consulta é bloqueada e o status relido na mesma transação da gravação.
  Consulta agendada ou cancelada é recusada com `409`;
- a data de registro é a do servidor; o formulário não a aceita;
- uma consulta pode ter várias observações;
- só há inclusão. Edição e exclusão ficam fora desta versão, e o Admin mostra
  as observações somente para leitura (sem o texto na listagem);
- `ObservacaoConsulta.consulta` é `PROTECT`: apagar a consulta com observações
  falha, e a exclusão do paciente já é bloqueada por elas (veja
  [Exclusão e inativação de pacientes](#exclusão-e-inativação-de-pacientes)).

**Auditoria.** Cada inclusão cria um `RegistroAuditoria` na mesma transação, com
profissional, `entidade='consulta'`, id da consulta, ação `OBSERVACAO`, horário
UTC e `correlation_id`. `campos` traz só os nomes (`tipo`, `observacao`), nunca o
texto. Se a gravação da trilha falhar, a observação não é salva e a resposta é
`503`. O log registra só os ids.

**Idempotência.** O formulário envia uma `chave_idempotencia` oculta; clientes
HTTP podem usar o cabeçalho `Idempotency-Key`. Reenviar a mesma chave com os
mesmos dados não duplica a observação nem a auditoria e mostra "já havia sido
registrada". A mesma chave com outros dados responde `422`. Uma falha não
consome a chave. Em `RequisicaoIdempotente.payload_hash` fica um HMAC (com a
chave clínica) de consulta, tipo e texto, não um hash simples do texto.

**Cifra em repouso.** `ObservacaoConsulta.observacao` usa
`agenda.cifra.TextoCifradoField` (Fernet): o texto é cifrado ao gravar e
decifrado ao ler, por qualquer caminho do ORM (view, Admin, `create`,
`bulk_create`, `update`). No banco fica `enc:v1:...`. Não é possível filtrar
por esse campo.

Defina `CLINICAL_ENCRYPTION_KEY`, uma chave **própria**, diferente da
`TOKEN_ENCRYPTION_KEY`. Sem ela, gravar ou ler observações falha. Em
`manage.py test` uma chave descartável é gerada sozinha.

```powershell
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Perder a chave torna os textos ilegíveis, e trocá-la sem listar a antiga também.
Para girar a chave, informe as duas separadas por vírgula, com a nova primeiro;
as observações antigas continuam abrindo e as novas usam a nova.

**Observações anteriores à cifra.** O texto gravado antes da US17 continua
legível, mas em texto puro. Depois de definir a chave e aplicar as migrações,
cifre-o (pode ser repetido):

```powershell
python manage.py cifrar_observacoes
```

Faça cópia do banco antes: sem a chave, o texto cifrado não volta.

## Dados de teste

```powershell
python manage.py popular_banco --senha "defina-uma-senha"
```

`seed_fake_data` gera uma carga maior; `--clear` apaga antes os dados da agenda.
Sem `--senha`, os profissionais criados não conseguem entrar.

## Google Calendar

`integracoes` implementa a autorização OAuth do Google Calendar e a tela de
gerenciamento em `/integracoes/google/`. O perfil e a navegação da agenda levam
a essa tela; a conexão e a desconexão continuam usando os endpoints próprios.
`GoogleCredencial` guarda o refresh token cifrado e os escopos autorizados.
O callback retorna à tela de gerenciamento e apresenta uma página explicativa
se o estado OAuth não puder ser validado.

Configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` e
`TOKEN_ENCRYPTION_KEY` no ambiente. O redirect URI precisa ser idêntico ao
autorizado no cliente OAuth do Google Cloud.

### Configurar em outra máquina

1. Instale Python 3.12 ou superior, clone o projeto, copie `.env.example` para
   `.env` e execute `.\scripts\bootstrap.ps1`. Sem `DATABASE_URL`, o projeto
   usa SQLite local.
2. No Google Cloud, habilite a **Google Calendar API**, configure a tela de
   consentimento OAuth e crie um cliente OAuth do tipo **Web application**.
   Se o app estiver em modo de teste, adicione a conta Google que fará o teste
   como usuário de teste.
3. Cadastre no cliente OAuth o URI
   `http://localhost:8000/integracoes/google/callback/` como redirect URI
   autorizado. Use o mesmo host e porta ao abrir o AgendaPsi no navegador.
4. Preencha `GOOGLE_CLIENT_ID` e `GOOGLE_CLIENT_SECRET` no `.env`. Gere
   `SECRET` e `TOKEN_ENCRYPTION_KEY` localmente com:

   ```powershell
   .\.venv\Scripts\python.exe -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
   .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Mantenha a mesma `TOKEN_ENCRYPTION_KEY` enquanto houver credenciais
   conectadas; trocar a chave impede decifrar os tokens já salvos. Nunca
   versione o `.env` nem compartilhe o `GOOGLE_CLIENT_SECRET`.
5. Para o teste local por HTTP, inicie o servidor na mesma sessão PowerShell
   com:

   ```powershell
   $env:OAUTHLIB_INSECURE_TRANSPORT = "1"
   .\.venv\Scripts\python.exe manage.py runserver localhost:8000
   ```

   Essa exceção é apenas para desenvolvimento local; em produção use HTTPS e
   não defina `OAUTHLIB_INSECURE_TRANSPORT`.
6. Cadastre ou use um profissional do AgendaPsi, entre no sistema, abra
   `/integracoes/google/` (também acessível pelo perfil e pela navegação) e
   clique em **Conectar Google Calendar**. Autorize o acesso com a conta Google
   adicionada como usuário de teste.

A autorização, a outbox e o worker de sincronização estão implementados.
As operações locais de criar, remarcar, cancelar e excluir consulta gravam
eventos na outbox dentro da mesma transação; após o commit, cada evento recebe
uma tentativa imediata de sincronização sem poder desfazer a operação local.
Execute o worker periodicamente para retries e pendências:

```powershell
.\.venv\Scripts\python.exe manage.py process_google_outbox
```

O worker usa o `google_event_id` determinístico para evitar duplicações,
preserva a consulta quando a API falha, aplica retries com backoff e mantém
eventos em ordem por versão. Para tentar novamente falhas definitivas:

```powershell
.\.venv\Scripts\python.exe manage.py process_google_outbox --reprocessar-falhas
```

## Verificar

```powershell
python manage.py check
```

```powershell
python manage.py makemigrations --check --dry-run
```

```powershell
python manage.py test agenda contas
```

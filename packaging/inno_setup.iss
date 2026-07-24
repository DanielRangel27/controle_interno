; Instalador do Controle Interno PGM (servidor ou estacao).
; Compilar com: iscc packaging\inno_setup.iss
; Requer que "packaging\prepare_bundle.ps1" tenha sido executado antes e que
; nssm.exe esteja presente em packaging\dist\ControleInterno\nssm.exe.

#define AppName "Controle Interno PGM"
#define AppVersion "1.0.3"
; version.iss e gerado por prepare_bundle.ps1 a partir de controle_interno\version.py
; e sobrescreve AppVersion para manter app, instalador e manifesto alinhados.
#ifexist "version.iss"
  #include "version.iss"
#endif
#define AppPublisher "Procuradoria do Municipio"
#define ServiceName "ControleInterno"

[Setup]
AppId={{7F3B2E10-4C9A-4F1B-9C2E-CONTROLEINTERNO}}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\ControleInterno
DefaultGroupName=Controle Interno PGM
DisableProgramGroupPage=yes
OutputBaseFilename=ControleInterno-Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Files]
Source: "dist\ControleInterno\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\Controle Interno PGM"; Filename: "{app}\launcher.bat"
Name: "{commondesktop}\Controle Interno PGM"; Filename: "{app}\launcher.bat"

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-ExecutionPolicy Bypass -Command ""& '{app}\nssm.exe' stop {#ServiceName}; & '{app}\nssm.exe' remove {#ServiceName} confirm"""; Flags: runhidden
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""ControleInterno-Sync"""; Flags: runhidden
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""ControleInterno-SyncSupabase"""; Flags: runhidden
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""ControleInterno-CheckUpdates"""; Flags: runhidden

[Code]
var
  NodePage: TInputQueryWizardPage;
  RolePage: TInputOptionWizardPage;
  DbModePage: TInputOptionWizardPage;
  DbPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  RolePage := CreateInputOptionPage(wpSelectDir,
    'Tipo de instalacao',
    'Como esta maquina vai funcionar?',
    'Escolha o papel desta instalacao. O servidor fica acessivel na rede;' + #13#10 +
    'a estacao roda localmente e sincroniza com o servidor.',
    True, False);
  RolePage.Add('Servidor (acessivel na rede, escuta 0.0.0.0:8088)');
  RolePage.Add('Estacao (uso local, escuta 127.0.0.1:8088)');
  RolePage.SelectedValueIndex := 1;

  NodePage := CreateInputQueryPage(RolePage.ID,
    'Identificacao desta maquina',
    'Como esta maquina sera identificada na sincronizacao',
    'Confirme um identificador unico para esta maquina. A conexao com o hub' + #13#10 +
    'Supabase, o repositorio de backup e a atualizacao automatica ja vem' + #13#10 +
    'configurados no instalador - nao e preciso digitar nada disso aqui.');
  NodePage.Add('Identificador (NODE_ID), ex.: servidor-pgm', False);
  NodePage.Values[0] := GetComputerNameString();

  DbModePage := CreateInputOptionPage(NodePage.ID,
    'Banco de dados',
    'Qual banco esta maquina vai usar?',
    'O padrao (SQLite) funciona sem configuracao e ja sincroniza com o hub' + #13#10 +
    'Supabase automaticamente. Use o modo avancado apenas se esta maquina' + #13#10 +
    'precisar de um PostgreSQL local dedicado.',
    True, False);
  DbModePage.Add('SQLite (padrao, recomendado para a maioria dos casos)');
  DbModePage.Add('PostgreSQL local (avancado)');
  DbModePage.SelectedValueIndex := 0;

  DbPage := CreateInputQueryPage(DbModePage.ID,
    'PostgreSQL local',
    'Parametros do banco (apenas no modo avancado)',
    'Preencha somente se escolheu o modo avancado. O host/porta apontam' + #13#10 +
    'para o PostgreSQL local desta maquina. A URL do Supabase (opcional)' + #13#10 +
    'sobrescreve a URL ja embutida no instalador - deixe em branco para usa-la.');
  DbPage.Add('Host do PostgreSQL local', False);
  DbPage.Add('Porta', False);
  DbPage.Add('Nome do banco', False);
  DbPage.Add('Usuario', False);
  DbPage.Add('Senha', True);
  DbPage.Add('URL do Supabase (deixe em branco para usar a embutida)', False);
  DbPage.Values[0] := '127.0.0.1';
  DbPage.Values[1] := '5432';
  DbPage.Values[2] := 'controle_interno';
  DbPage.Values[3] := 'postgres';
end;

function UsePostgres(): Boolean;
begin
  Result := DbModePage.SelectedValueIndex = 1;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if PageID = DbPage.ID then
    Result := not UsePostgres();
end;

function DbEngineValue(): String;
begin
  if UsePostgres() then
    Result := 'postgres'
  else
    Result := 'sqlite';
end;

function NodeRole(): String;
begin
  if RolePage.SelectedValueIndex = 0 then
    Result := 'server'
  else
    Result := 'workstation';
end;

function BindAddress(): String;
begin
  if RolePage.SelectedValueIndex = 0 then
    Result := '0.0.0.0:8088'
  else
    Result := '127.0.0.1:8088';
end;

procedure RunPowerShell(const ScriptFile, ExtraArgs: String);
var
  ResultCode: Integer;
  Params: String;
begin
  Params := '-ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\') + ScriptFile + '" ' + ExtraArgs;
  if not Exec('powershell.exe', Params, '', SW_SHOW, ewWaitUntilTerminated, ResultCode) then
    MsgBox('Falha ao executar ' + ScriptFile, mbError, MB_OK)
  else if ResultCode <> 0 then
    MsgBox(ScriptFile + ' terminou com codigo ' + IntToStr(ResultCode) + '.', mbError, MB_OK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  NodeId, Bind, Role, DbArgs: String;
begin
  if CurStep = ssPostInstall then
  begin
    NodeId := NodePage.Values[0];
    Bind := BindAddress();
    Role := NodeRole();

    // Banco: SQLite por padrao. No modo avancado, PostgreSQL local; a URL do
    // Supabase so e passada quando o usuario a preenche (senao vem embutida).
    DbArgs := ' -DbEngine "' + DbEngineValue() + '"';
    if UsePostgres() then
    begin
      DbArgs := DbArgs +
        ' -DbHost "' + DbPage.Values[0] + '"' +
        ' -DbPort "' + DbPage.Values[1] + '"' +
        ' -DbName "' + DbPage.Values[2] + '"' +
        ' -DbUser "' + DbPage.Values[3] + '"' +
        ' -DbPassword "' + DbPage.Values[4] + '"';
      if DbPage.Values[5] <> '' then
        DbArgs := DbArgs + ' -SupabaseUrl "' + DbPage.Values[5] + '"';
    end;

    // O Remote (Git), a URL do Supabase e a URL de atualizacao vem embutidos
    // em deploy_defaults.env. O post_install le esses padroes, gera o .env e
    // cria as tarefas agendadas (sync Git, sync Supabase e atualizacao).
    RunPowerShell('post_install.ps1',
      '-InstallDir "' + ExpandConstant('{app}') + '"' +
      ' -NodeId "' + NodeId + '"' +
      ' -NodeRole "' + Role + '"' +
      ' -Bind "' + Bind + '"' +
      ' -ServiceName "{#ServiceName}"' +
      DbArgs);

    RunPowerShell('install_service.ps1',
      '-InstallDir "' + ExpandConstant('{app}') + '"' +
      ' -Bind "' + Bind + '"' +
      ' -ServiceName "{#ServiceName}"');
  end;
end;

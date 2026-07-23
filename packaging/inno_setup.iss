; Instalador do Controle Interno PGM (servidor ou estacao).
; Compilar com: iscc packaging\inno_setup.iss
; Requer que "packaging\prepare_bundle.ps1" tenha sido executado antes e que
; nssm.exe esteja presente em packaging\dist\ControleInterno\nssm.exe.

#define AppName "Controle Interno PGM"
#define AppVersion "1.0.0"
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
    'Identificacao e sincronizacao',
    'Parametros de rede e backup',
    'Informe um identificador unico para esta maquina e o repositorio Git' + #13#10 +
    'privado usado para backup/sincronizacao.');
  NodePage.Add('Identificador (NODE_ID), ex.: servidor-pgm', False);
  NodePage.Add('Repositorio Git de backup (URL), opcional', False);
  NodePage.Values[0] := GetComputerNameString();

  DbModePage := CreateInputOptionPage(NodePage.ID,
    'Banco de dados',
    'Qual banco esta maquina vai usar?',
    'O padrao (SQLite) funciona sem configuracao. O modo avancado usa um' + #13#10 +
    'PostgreSQL local e pode sincronizar com o hub Supabase quando houver rede.',
    True, False);
  DbModePage.Add('SQLite (padrao, recomendado para a maioria dos casos)');
  DbModePage.Add('PostgreSQL local + Supabase (avancado)');
  DbModePage.SelectedValueIndex := 0;

  DbPage := CreateInputQueryPage(DbModePage.ID,
    'PostgreSQL / Supabase',
    'Parametros do banco (apenas no modo avancado)',
    'Preencha somente se escolheu o modo avancado. O host/porta apontam' + #13#10 +
    'para o PostgreSQL local; a URL do Supabase habilita o sync do hub.');
  DbPage.Add('Host do PostgreSQL local', False);
  DbPage.Add('Porta', False);
  DbPage.Add('Nome do banco', False);
  DbPage.Add('Usuario', False);
  DbPage.Add('Senha', True);
  DbPage.Add('URL do Supabase (opcional)', False);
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
  NodeId, Remote, Bind, Role, DbArgs: String;
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    NodeId := NodePage.Values[0];
    Remote := NodePage.Values[1];
    Bind := BindAddress();
    Role := NodeRole();

    DbArgs := ' -DbEngine "' + DbEngineValue() + '"';
    if UsePostgres() then
      DbArgs := DbArgs +
        ' -DbHost "' + DbPage.Values[0] + '"' +
        ' -DbPort "' + DbPage.Values[1] + '"' +
        ' -DbName "' + DbPage.Values[2] + '"' +
        ' -DbUser "' + DbPage.Values[3] + '"' +
        ' -DbPassword "' + DbPage.Values[4] + '"' +
        ' -SupabaseUrl "' + DbPage.Values[5] + '"';

    RunPowerShell('post_install.ps1',
      '-InstallDir "' + ExpandConstant('{app}') + '"' +
      ' -NodeId "' + NodeId + '"' +
      ' -NodeRole "' + Role + '"' +
      ' -Remote "' + Remote + '"' +
      ' -Bind "' + Bind + '"' +
      DbArgs);

    RunPowerShell('install_service.ps1',
      '-InstallDir "' + ExpandConstant('{app}') + '"' +
      ' -Bind "' + Bind + '"' +
      ' -ServiceName "{#ServiceName}"');

    // Tarefa agendada de sincronizacao a cada 15 minutos (se houver remote).
    if Remote <> '' then
      Exec('schtasks.exe',
        '/Create /F /SC MINUTE /MO 15 /TN "ControleInterno-Sync"' +
        ' /TR "powershell.exe -ExecutionPolicy Bypass -File ""' +
        ExpandConstant('{app}\run_sync.ps1') + '"" -InstallDir ""' +
        ExpandConstant('{app}') + '""" /RL HIGHEST',
        '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

    // Tarefa de sync com o Supabase a cada 1 minuto (modo avancado com URL).
    if UsePostgres() and (DbPage.Values[5] <> '') then
      Exec('schtasks.exe',
        '/Create /F /SC MINUTE /MO 1 /TN "ControleInterno-SyncSupabase"' +
        ' /TR "powershell.exe -ExecutionPolicy Bypass -File ""' +
        ExpandConstant('{app}\run_sync_supabase.ps1') + '"" -InstallDir ""' +
        ExpandConstant('{app}') + '""" /RL HIGHEST',
        '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;

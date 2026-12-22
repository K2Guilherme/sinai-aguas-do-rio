param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9]{3,15}$')][string]$Matricula,
    [switch]$SomenteSelecionar
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase, System.Windows.Forms, System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class SinaiPointer {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr handle);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
}
'@
$portalHost = 'servicosonline.aguasdorio.com.br'
$rotaFaturas = '/faturas-segunda-via'
$padraoPortal = 'Ag.ncia Virtual.*guas do Rio'
$codigoExato = '(?<!\d)' + [regex]::Escape($Matricula) + '(?!\d)'
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker

function Elementos($Raiz, $Tipo) {
    $tipoProp = [Windows.Automation.AutomationElement]::ControlTypeProperty
    $cond = [Windows.Automation.PropertyCondition]::new($tipoProp, $Tipo)
    $Raiz.FindAll([Windows.Automation.TreeScope]::Descendants, $cond)
}

function Aguarde([scriptblock]$Verificar, [int]$Segundos, [string]$Falha) {
    $limite = [DateTime]::UtcNow.AddSeconds($Segundos)
    do {
        $valor = & $Verificar
        if ($valor) { return $valor }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $limite)
    throw $Falha
}

function Janelas-Edge {
    $raiz = [Windows.Automation.AutomationElement]::RootElement
    $processos = @(Get-Process msedge -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    $raiz.FindAll([Windows.Automation.TreeScope]::Children, [Windows.Automation.Condition]::TrueCondition) | Where-Object {
        $_.Current.NativeWindowHandle -ne 0 -and $_.Current.ProcessId -in $processos
    }
}

function Portal-Atual([switch]$MatriculaConfirmada) {
    $raizes = @([Windows.Automation.AutomationElement]::FromHandle($janela))
    if ($MatriculaConfirmada) { $raizes += @(Janelas-Edge | Where-Object { $_.Current.NativeWindowHandle -ne $janela }) }
    foreach ($raiz in $raizes) {
        foreach ($doc in (Elementos $raiz ([Windows.Automation.ControlType]::Document))) {
            if ($doc.Current.Name -notmatch $padraoPortal) { continue }
            $valor = $doc.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
            $uri = $null
            if ([uri]::TryCreate($valor, [UriKind]::Absolute, [ref]$uri) -and $uri.Scheme -eq 'https' -and $uri.Host -eq $portalHost) {
                if ($MatriculaConfirmada -and -not (Matricula-Ativa $doc)) { continue }
                return [pscustomobject]@{ Documento = $doc; Uri = $uri; Janela = $raiz.Current.NativeWindowHandle }
            }
        }
    }
}

function Texto($Doc, [string]$Padrao) {
    Elementos $Doc ([Windows.Automation.ControlType]::Text) | Where-Object { $_.Current.Name -match $Padrao }
}

function Matricula-Ativa($Doc) {
    $troca = @(Texto $Doc '^TROCAR MATR.CULA$')
    if ($troca.Count -ne 1) { return $false }
    $grupo = $walker.GetParent($walker.GetParent($troca[0]))
    if ($null -eq $grupo) { return $false }
    return [bool](Texto $grupo $codigoExato | Select-Object -First 1)
}

function Clicar-Opcao($Elemento) {
    $shell = New-Object -ComObject WScript.Shell
    if ([SinaiPointer]::GetForegroundWindow() -ne $janela) {
        [void]$shell.AppActivate([int]$edge.Id)
        [void][SinaiPointer]::SetForegroundWindow([IntPtr]$janela)
        [void](Aguarde { [SinaiPointer]::GetForegroundWindow() -eq $janela } 5 'FOCO_PORTAL')
    }
    $area = $Elemento.Current.BoundingRectangle
    $portal = Portal-Atual
    if (-not $portal -or $Elemento.Current.IsOffscreen) { throw 'OPCAO_ENCOBERTA' }
    $visao = $portal.Documento.Current.BoundingRectangle
    $modal = @(Elementos $portal.Documento ([Windows.Automation.ControlType]::Window) | Where-Object { -not $_.Current.IsOffscreen })
    $ponto = [Windows.Point]::new([int]($area.Left + [Math]::Min(135, $area.Width * 0.25)),
        [int]($area.Top + [Math]::Min(50, $area.Height * 0.30)))
    if ($modal.Count -eq 1 -and $visao.Contains($ponto) -and $modal[0].Current.BoundingRectangle.Contains($ponto)) {
        [System.Windows.Forms.Cursor]::Position = [Drawing.Point]::new([int]$ponto.X, [int]$ponto.Y)
        [SinaiPointer]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
        [SinaiPointer]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
        return
    }
    $id = $Elemento.GetRuntimeId() -join ':'
    foreach ($x in 0.2, 0.4, 0.65, 0.85) {
        foreach ($y in 0.3, 0.5, 0.7) {
            $ponto = [Windows.Point]::new([int]($area.Left + $area.Width * $x), [int]($area.Top + $area.Height * $y))
            $alvo = [Windows.Automation.AutomationElement]::FromPoint($ponto)
            for ($nivel = 0; $nivel -lt 10 -and $null -ne $alvo; $nivel++) {
                if (($alvo.GetRuntimeId() -join ':') -eq $id) {
                    [System.Windows.Forms.Cursor]::Position = [Drawing.Point]::new([int]$ponto.X, [int]$ponto.Y)
                    [SinaiPointer]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
                    [SinaiPointer]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
                    return
                }
                $alvo = [Windows.Automation.TreeWalker]::RawViewWalker.GetParent($alvo)
            }
        }
    }
    throw 'OPCAO_ENCOBERTA'
}

try {
    $portais = @(foreach ($raiz in (Janelas-Edge)) {
        foreach ($aba in (Elementos $raiz ([Windows.Automation.ControlType]::TabItem))) {
            if ($aba.Current.Name -match $padraoPortal) {
                [pscustomobject]@{ Processo = $raiz.Current.ProcessId; Janela = $raiz.Current.NativeWindowHandle; Aba = $aba }
            }
        }
    })
    if ($portais.Count -eq 0) { throw 'ABA_PORTAL' }
    if ($portais.Count -gt 1) { throw 'ABAS_PORTAL' }
    $edge = Get-Process -Id $portais[0].Processo
    $janela = $portais[0].Janela
    $selecao = $portais[0].Aba.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern)
    if (-not $selecao.Current.IsSelected) { $selecao.Select() }
    $portal = Aguarde { Portal-Atual } 6 'DOCUMENTO_PORTAL'
    if ($portal.Uri.AbsolutePath -match '^/entrar') { throw 'LOGIN_NECESSARIO' }

    if ($portal.Uri.AbsolutePath -ne $rotaFaturas) {
        $shell = New-Object -ComObject WScript.Shell
        if (-not $shell.AppActivate([int]$edge.Id)) { throw 'FOCO_PORTAL' }
        $shell.SendKeys('^l')
        $shell.SendKeys("https://$portalHost$rotaFaturas")
        $shell.SendKeys('{ENTER}')
    }
    $portal = Aguarde {
        $atual = Portal-Atual
        if ($atual -and $atual.Uri.AbsolutePath -match '^/entrar') { throw 'LOGIN_NECESSARIO' }
        if ($atual -and $atual.Uri.AbsolutePath -eq $rotaFaturas -and (Texto $atual.Documento '^TROCAR MATR.CULA$' | Select-Object -First 1)) { $atual }
    } 15 'PAGINA_FATURAS'

    if (-not (Matricula-Ativa $portal.Documento)) {
        $doc = $portal.Documento
        $modal = @(Elementos $doc ([Windows.Automation.ControlType]::Window) | Where-Object { -not $_.Current.IsOffscreen })
        if ($modal.Count -eq 0) {
            $troca = @(Texto $doc '^TROCAR MATR.CULA$')
            if ($troca.Count -ne 1) { throw 'CONTROLE_TROCA' }
            $walker.GetParent($troca[0]).GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
        }
        $opcao = Aguarde {
            $atual = Portal-Atual
            if (-not $atual) { return }
            $itens = @(Elementos $atual.Documento ([Windows.Automation.ControlType]::ListItem) | Where-Object {
                $_.Current.Name -match ('^\s*Matr.cula\D{0,12}' + $codigoExato)
            })
            if ($itens.Count -gt 1) { throw 'MATRICULA_AMBIGUA' }
            if ($itens.Count -eq 1) { $itens[0] }
        } 8 'MATRICULA_NAO_LISTADA'
        $opcao.GetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern).ScrollIntoView()
        Clicar-Opcao $opcao
        $portal = Aguarde {
            $atual = Portal-Atual -MatriculaConfirmada
            if ($atual -and $atual.Uri.AbsolutePath -eq $rotaFaturas) { $atual }
        } 14 'MATRICULA_NAO_CONFIRMADA'
        $janela = $portal.Janela
    }
    if ($SomenteSelecionar) {
        Write-Output 'SELECAO_CONFIRMADA'
        exit 0
    }
    $inicioFaturas = [DateTime]::UtcNow
    $botao = Aguarde {
        $atual = Portal-Atual
        if ($atual -and (Matricula-Ativa $atual.Documento)) {
            $disponivel = Elementos $atual.Documento ([Windows.Automation.ControlType]::Button) | Where-Object {
                $_.Current.IsEnabled -and $_.Current.Name -match '^[\s\p{Co}]*(?:(?:EMITIR\s+)?2[^\s\d]?\s+VIA|BAIXAR FATURA)\s*$'
            } | Select-Object -First 1
            if ($disponivel) { $disponivel; return }
            $aviso = Texto $atual.Documento '(?:(?:faturas?|contas?|tudo)\s+em\s+dia|n.o (?:possui|tem|h.|existem?) faturas? em aberto|n.o encontramos faturas? em aberto|(?:sem|nenhuma) faturas? em aberto)' |
                Where-Object { -not $_.Current.IsOffscreen } | Select-Object -First 1
            if ($aviso -and ([DateTime]::UtcNow - $inicioFaturas).TotalSeconds -ge 5) { throw 'SEM_FATURAS' }
        }
    } 12 'FATURA_NAO_LOCALIZADA'
    $botao.GetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern).ScrollIntoView()
    $botao.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Write-Output 'DOWNLOAD_SOLICITADO'
} catch {
    $codigo = $_.Exception.Message
    if ($codigo -match '^[A-Z_]+$') { Write-Output $codigo }
    else { Write-Output 'PORTAL_INACESSIVEL' }
    exit 1
}

# ast_helper.ps1
param([string]$CmdBase64)

$bytes = [System.Convert]::FromBase64String($CmdBase64)
$CommandText = [System.Text.Encoding]::UTF8.GetString($bytes)

$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($CommandText, [ref]$tokens, [ref]$errors)

$commands = @()
$elements = @()
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.CommandAst] }, $true) | ForEach-Object {
    $name = $_.GetCommandName()
    if ($name) { $commands += $name }
    foreach ($elem in $_.CommandElements) {
        $elements += $elem.Extent.Text
    }
}

$invokes = @()
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.InvokeMemberExpressionAst] }, $true) | ForEach-Object {
    $member = $_.Member.Extent.Text
    if ($member) { $invokes += $member }
}

$types = @()
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.TypeExpressionAst] }, $true) | ForEach-Object {
    $types += $_.TypeName.FullName
}

$scriptblocks = @()
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.ScriptBlockExpressionAst] }, $true) | ForEach-Object {
    $scriptblocks += $_.Extent.Text
}

$strings = @()
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.StringConstantExpressionAst] }, $true) | ForEach-Object {
    $strings += $_.Value
}

$result = @{
    commands = $commands
    invokes = $invokes
    types = $types
    elements = $elements
    scriptblocks = $scriptblocks
    strings = $strings
    has_parse_errors = ($errors.Count -gt 0)
}

$result | ConvertTo-Json -Compress

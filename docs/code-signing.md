# 官网与 Windows 发布者

官方域名为 https://fctrl.app。应用设置、MSI 的“有关信息”和签名的描述链接使用该地址。网站、DNS、HTTPS 及配置分享后台在独立网站仓库部署。Release 工作流按清单将已验证的 MSI 和可选的 Setup EXE 发布到 GitHub Releases。

## 当前状态

正式版 v0.3.145、预览版 v0.3.272-snap 及普通 GitHub Actions 构建未签名。发布附件中的 SHA-256 只用于文件完整性校验。品牌名称 `FluentControl`、MSI Manufacturer 和文件 Company 只是产品元数据，不代表 Windows 已验证的发布者。

“发布者未知”需要给应用及 MSI 添加有效的 Authenticode 代码签名。官网域名和 HTTPS 证书不能替代代码签名证书，自签名证书也不会自动获得其他用户的 Windows 信任。发布者名称来自证书中经过身份验证的个人或组织，不能任意改成域名。

SmartScreen 还会检查应用信誉；有效签名不保证新版本立即消除所有提示。不要通过关闭 Windows 防护、导入自签名根证书或修改安全策略来分发应用。

## 已准备的签名入口

在 Windows 签名机器上准备受信任 CA 颁发的有效代码签名证书、供应商要求的硬件令牌/HSM 或密钥提供程序、Windows SDK SignTool，以及供应商提供的 RFC 3161 时间戳地址。证书在 Personal / My 存储区中，私钥可以由硬件提供，不需要导出。

使用 PowerShell 7，在干净的 Windows 构建环境准备自建的 USB 恢复程序和应用。示例版本仅演示参数，打包前改成新版本号。恢复工具步骤会下载依赖、构建本仓库的 Python 工具并运行其离线测试。

```powershell
$version = '0.3.100'
$signing = @{
    RequireSigned = $true
    CertificateThumbprint = '<证书的 40 位指纹>'
    TimestampUrl = '<供应商的 RFC 3161 地址>'
}
./scripts/Get-Esptool.ps1
dotnet publish src/FluentControl/FluentControl.csproj -c Release -p:PublishProfile=Installer -p:Platform=x64 -p:Version=$version -o publish
if ($LASTEXITCODE -ne 0) { throw 'Publish failed' }
./scripts/Build-Msi.ps1 -Version $version @signing
./scripts/Build-Setup.ps1 -Version $version @signing
```

默认使用 `Cert:\CurrentUser\My`，机器证书使用 `-MachineStore`，也可指定 `-SignToolPath`。证书指纹是公开标识；不要把私钥、PFX、密码或令牌 PIN 提交仓库或发到聊天中。云签名服务不暴露 Windows 证书存储时，需要接入对应提供方，当前脚本不假装已支持其认证。

## 签名顺序和检查

1. `Build-Msi.ps1` 只签主程序、`FluentControl.DdcHost`、`FluentControl.FcsGateway` 各自的 EXE、DLL，以及自建的 `esptool/fcs-recovery.exe`。上游的 `esptool.exe` 和第三方依赖保持原样。签名后生成文件摘要、打包并签 MSI。单独发布到 `artifacts/fcs-gateway/` 的另一份 Gateway 不在此流程内。
2. `Build-Setup.ps1` 在签名模式下先校验内嵌 MSI 的版本、有效嵌入签名、证书指纹和时间戳。签好前端再计算体积，生成 Bundle 后复核 MSI 摘要，分离并签 Burn 缓存引擎，重新附加后签最终 EXE。两次打包应使用同一张证书。
3. `Sign-Artifacts.ps1` 使用 SHA-256 文件和时间戳摘要，并调用 SignTool 验签。`Get-ArtifactSignature.ps1` 复核签名状态、证书指纹和时间戳。任何签名步骤失败都应停止发布。开发构建不传签名参数，可不准备恢复程序。

## 验证范围

`artifacts/obj/msi-<版本>/signatures.json` 和 `artifacts/obj/setup-<版本>/signatures.json` 记录各自的文件、状态、发布者、证书指纹和时间戳情况。最终体积及 SHA-256 见同目录的 `size-report.json`。

运行 `./tests/installer/Test-WixPolicy.ps1` 会一并执行 `Test-InstallerSigning.ps1`。离线测试使用临时文件、模拟签名结果和模拟打包命令，覆盖签名参数缺失、签名范围、签后摘要、错误发布者及缺失时间戳。普通 CI 未接入真实签名身份。正式发布前还需在独立 Windows 环境验证实际证书链、时间戳、安装和升级。只发布同一成功主干构建中通过测试的原始产物，已有发布附件保持不变。

## Microsoft Store 渠道

商店版使用 x64 MSIX。通过商店审核后由微软为分发包签名。商店身份不能用于签署官网上的 EXE 或 MSI。商店程序通过“设置”打开 Microsoft Store 更新页，并由 Windows“启动应用”管理托盘启动，不写入独立版快捷方式。两种渠道共用订阅链接的格式检查。

在干净目录中按上面的步骤准备恢复工具和自包含发布目录。准备好 Windows SDK 的 MakeAppx 后，使用 PowerShell 7.2 或以上验证布局。

```powershell
./scripts/Build-StorePackage.ps1 -LayoutTest -PublishDirectory publish
```

该命令使用临时标识，生成带有 `DO-NOT-UPLOAD` 标记的未签名试包。工具检查输入、生成图标和清单，运行 MakeAppx 的语义检查，再逐个核对解包文件的 SHA-256。输出目录为 `artifacts/msix-*`，检查结果见其中的 `verified.json`。试包不能用于提交或公开下载。

可用 `./tests/installer/Test-StorePackage.ps1 -PublishDirectory publish -Report $report` 复查试包。将 `$report` 设为本次生成的 `verified.json` 路径。测试覆盖标识和版本输入错误、归档完整性、协议、启动任务与语言清单，不会运行安装程序。

保留产品名后，从合作伙伴中心复制应用的三个标识字段到对应变量，再用已验证的主干发布目录构建商店提交候选包。不要把登录邮箱当作发布者名称。默认包版本为 `1.3.N.0`，N 取自主程序文件版本的第三段。首次提交和更新都需检查版本顺序和应用标识。

```powershell
./scripts/Build-StorePackage.ps1 -PublishDirectory publish -Name $packageName -Publisher $publisher -PublisherDisplayName $publisherDisplayName
```

打包成功只表示文件布局通过检查。上架前还要在独立 Windows 环境验证安装、启动与退出、托盘、协议唤起、屏幕控制、网关与 USB 恢复，以及升级和两种渠道的配置迁移。启动项默认关闭。审核资料需说明桌面程序使用 `runFullTrust` 的原因。脚本不会注册账号、签名或向商店提交文件。

## 微软说明

- [SignTool 参数、时间戳和签名验证](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
- [商店 MSIX 和官网直装签名](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options)
- [桌面程序清单与打包](https://learn.microsoft.com/en-us/windows/msix/desktop/desktop-to-uwp-manual-conversion)
- [Smart App Control 代码签名要求](https://learn.microsoft.com/en-us/windows/apps/develop/smart-app-control/code-signing-for-smart-app-control)
- [SmartScreen 检查应用与下载信誉](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/)

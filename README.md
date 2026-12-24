<div align="center">
  <img src="https://qna.smzdm.com/201805/03/5aeb02b7628e87053.jpg_e1080.jpg" alt="Phicomm N1" width="320" style="border-radius: 8px; box-shadow: 0 4px 8px rgba(0,0,0,0.1);">

  <h1>Phicomm N1 · ImmortalWrt</h1>
  
  <p><em>基于 ImmortalWrt 稳定版，专为斐讯 N1 深度定制的旁路由固件</em></p>

  <a href="https://github.com/immortalwrt/immortalwrt"><img src="https://img.shields.io/badge/ImmortalWrt-25.12.2-blue.svg?style=flat-square" alt="ImmortalWrt"></a>
  <a href="https://github.com/unifreq/openwrt_packit"><img src="https://img.shields.io/badge/Kernel-6.18.68--flippy--95%2B-orange.svg?style=flat-square" alt="Kernel 6.18.68-flippy-95+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--2.0-green.svg?style=flat-square" alt="License"></a>

  <br><br>
  
  [**📥 下载最新固件**](https://github.com/spadesv/N1-ImmortalWrt/releases) &nbsp;&nbsp;|&nbsp;&nbsp; [📖 查阅安装指南](#-刷入-emmc)

</div>

---

## 📌 核心概览

| 📦 新构建版本 | 详情 | 🔑 登录信息 | 详情 |
| :--- | :--- | :--- | :--- |
| **系统** | ImmortalWrt 25.12.2 | **管理页面** | [http://192.168.2.253](http://192.168.2.253) |
| **内核** | 6.18.68（Flippy-95+） | **用户名** | `root` |
| **主题** | Carbon 1.2.4-r1 | **密码** | *(空)* 首登后设置 |

<br>

## 🧩 内置组件

| 用途 | 包含组件 |
| :--- | :--- |
| **🧰 网络工具** | `HomeProxy 26.298.29275~c84adb9`（核心： `sing-box 1.12.25-r1`） |
| **🧩 内核扩展** | `kmod-nft-queue` · `kmod-nft-socket` · `kmod-dummy` 及相关依赖 |
| **⚙️ 系统管理** | 防火墙 · 软件包管理 · ttyd 网页终端 |
| **🔎 诊断工具** | `iperf3` · `mtr` · `CoreMark` · `htop` · `tcpdump` · `ethtool` |
| **💾 安装维护** | eMMC 安装 · 固件升级 · 备份与恢复 |

> 💡 **扩展说明**
>
> 固件已预装 WireGuard、dae 和 daed 所需的内核依赖。可在 LuCI 软件包管理中按需安装 `luci-proto-wireguard`、`luci-app-dae` 或 `luci-app-daed`。
>
> 单独升级 HomeProxy 或 sing-box 前，请先确认两者的版本兼容性。

<br>

## 🔌 网络配置

- **默认 IP**：`192.168.2.253`
- **默认网关**：`192.168.2.1`
- **默认 DNS**：`192.168.2.1`

> 💡 如需修改以上设置，请在 LuCI 中打开 **网络 → 接口**，编辑 **LAN** 接口。旧版固件的默认地址请查看[对应版本的发布说明](https://github.com/spadesv/N1-ImmortalWrt/releases)。

<br>

## 💾 刷入 eMMC

> ⚠️ **警告**：安装将重新分区并**彻底清除 eMMC 中的原有系统、配置和数据**，请提前备份。

1. **准备镜像**：下载固件及 `SHA256SUMS`，校验 `.img.gz` 文件。
2. **U 盘引导**：使用 [Rufus](https://rufus.ie/zh/#download) 或 [balenaEtcher](https://etcher.balena.io/#download-etcher) 等工具将镜像写入 U 盘，从 U 盘启动 N1 并确认系统运行正常。
3. **执行安装**：安装使用镜像中的出厂系统，默认保留现有底层引导。U 盘上修改的密码、配置及后装软件不会迁入 eMMC。通过 SSH 登录 N1，执行以下安装命令：
   
   ```bash
   ssh root@192.168.2.253
   emmc
   ```

4. **确认写入**：核对终端提示信息，手动输入 `yes`（直接回车将取消安装），等待写入完毕。
5. **切换引导**：执行 `poweroff` 关机，等待系统停止后断电，移除 U 盘，再重新上电启动。

*无需选择机型和文件系统：引导分区 `EMMC_BOOT` 采用 FAT32，系统分区 `EMMC_ROOTFS1`、`EMMC_ROOTFS2` 及数据分区 `EMMC_SHARED` 均采用 Btrfs 文件系统。*

<br>

## 配置恢复

在 **系统 → 备份与更新 → 配置** 中单击 **打开列表**，可查看本次备份的文件。系统会合并自定义清单、ImmortalWrt 保留规则和已修改的 APK 软件包配置，自动去重。自动发现不会改写自定义清单。

在 **系统 → 备份与更新** 中上传备份归档，核对文件列表后单击 **继续**。恢复时保留当前备份清单和挂载设置。若归档中有本机未声明的路径，将停止恢复并显示该路径。请保持供电，并避免同时修改配置。

R26 起，写入失败时系统会尝试还原原配置并取消自动重启。突然断电或存储故障可能中断回滚。若提示配置恢复未完成，请保持设备运行，通过 SSH 查看 `/.reserved/.n1-restore/journal` 中的文件路径及原件位置。核实配置前，请勿删除恢复目录或原件。恢复记录可能包含敏感信息，请勿公开上传。

<br>

## 🔄 固件升级

**适用范围**

LuCI 网页升级仅适用于已将本项目固件安装到 eMMC 且分区布局兼容的 N1。可刷入同一 ImmortalWrt 版本的新构建，也可在同一稳定分支（如 `25.12.x`）内升级。不支持跨分支升级或降级。

> 📌 升级前请备份配置，并保留可用的启动 U 盘。升级期间保持网络和供电正常。

1. 从 eMMC 启动进入系统后台。
2. 导航至 **系统 → 备份与更新** 页面。
3. 上传本项目新版本的 `.img.gz` 固件，校验通过后确认升级。页面会显示当前进度，完成后设备自动重启。

固件采用 A/B 双系统分区，升级时将新固件写入备用分区，校验通过后重启并切换到新系统。两个系统共用启动分区，新系统启动失败时需通过启动 U 盘救援，手动恢复旧系统的引导文件。同一份镜像兼顾 U 盘启动、eMMC 安装和固件升级，包含可直接启动的系统及安装和升级所需的系统与引导文件归档，因此下载体积较大。

**配置保留策略**：
默认勾选“保留当前配置和登录密码”。勾选后，升级时会重新安装额外软件包。缺包或依赖不兼容时会停止升级。取消勾选，将使用新固件的默认配置，原登录密码和额外安装的软件包不会保留。请使用新固件发布说明中的默认地址重新连接并设置密码。固件升级会保留数据分区内的文件。

**查看升级日志**

从 eMMC 启动时，若升级或重置失败，请在重试前通过 SSH 查看最近一次操作的日志。重新校验固件或开始升级、重置会覆盖该日志。

```sh
disk=$(awk '$2 == "/" { print $1; exit }' /proc/mounts)
case "$disk" in
    /dev/mmcblk*p[23])
        disk=${disk#/dev/}
        tail -n 80 "/mnt/${disk%p?}p4/.n1-upgrade/upgrade.log"
        ;;
    *) echo "请确认设备已从 eMMC 启动。" ;;
esac
```

若提示启动文件尚未通过核验，请保持设备运行，勿重启、断电或删除启动备份。分享日志前请隐去敏感信息。

<br>

---

## 🙏 致谢

<div align="center">
  <p>
    <a href="https://github.com/openwrt/openwrt">OpenWrt / LuCI</a> · 
    <a href="https://github.com/immortalwrt/immortalwrt">ImmortalWrt</a> · 
    <a href="https://github.com/unifreq/openwrt_packit">Flippy</a> · 
    <a href="https://github.com/ophub/amlogic-s9xxx-openwrt">ophub</a> · 
    <a href="https://github.com/immortalwrt/homeproxy">HomeProxy</a> · 
    <a href="https://github.com/SagerNet/sing-box">sing-box</a> · 
    <a href="https://github.com/mrjoechen/luci-theme-carbon">Carbon</a>
  </p>
  <br>
  <p>由 <b>SpadesV</b> 集成与维护，非 ImmortalWrt 官方发布。</p>
  <p><sup><em>项目主要采用 <a href="LICENSE">GPL-2.0-only</a>，个别文件和第三方组件按各自标注的许可证分发。</em></sup></p>
</div>

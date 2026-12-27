<div align="center">
  <img src="https://qna.smzdm.com/201805/03/5aeb02b7628e87053.jpg_e1080.jpg" alt="Phicomm N1" width="320" style="border-radius: 8px; box-shadow: 0 4px 8px rgba(0,0,0,0.1);">

  <h1>Phicomm N1 · ImmortalWrt</h1>
  
  <p><em>基于 ImmortalWrt 稳定版，专为斐讯 N1 深度定制的旁路由固件</em></p>

  <a href="https://github.com/immortalwrt/immortalwrt"><img src="https://img.shields.io/badge/ImmortalWrt-25.12.2-blue.svg?style=flat-square" alt="ImmortalWrt"></a>
  <a href="https://github.com/unifreq/openwrt_packit"><img src="https://img.shields.io/badge/Kernel-6.18.71--flippy--95%2B-orange.svg?style=flat-square" alt="Kernel 6.18.71-flippy-95+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--2.0-green.svg?style=flat-square" alt="License"></a>

  <br><br>
  
  [**📥 下载最新固件**](https://github.com/spadesv/N1-ImmortalWrt/releases) &nbsp;&nbsp;|&nbsp;&nbsp; [📖 查阅安装指南](#-刷入-emmc)

</div>

---

## 📌 核心概览

| 📦 固件版本 | 详情 | 🔑 登录信息 | 详情 |
| :--- | :--- | :--- | :--- |
| **系统** | ImmortalWrt 25.12.2 | **管理页面** | [http://192.168.2.253](http://192.168.2.253) |
| **内核** | 6.18.71（Flippy-95+） | **用户名** | `root` |
| **主题** | Carbon 1.2.6-r1 | **密码** | *(空)* 首登后设置 |

## 📸 界面预览

| 系统概览 | 系统信息 |
| :---: | :---: |
| [![系统概览](docs/images/overview.webp)](docs/images/overview.webp) | [![系统信息](docs/images/system.webp)](docs/images/system.webp) |

## 🧩 内置组件

| 用途 | 组件与说明 |
| :--- | :--- |
| **🧰 网络工具** | `HomeProxy 26.298.29275~c84adb9` · `sing-box 1.12.25-r1`<br>单独升级其中一项前，请先确认两者的版本兼容性。 |
| **🧩 内核扩展** | `kmod-nft-queue` · `kmod-nft-socket` · `kmod-dummy` 及相关依赖 |
| **🔌 网络扩展** | WireGuard、dae 和 daed 的内核依赖已预装，可在 LuCI 中按需安装插件。<br>`luci-proto-wireguard` · `luci-app-dae` · `luci-app-daed` |
| **⚙️ 系统管理** | 防火墙 · 软件包管理 · ttyd 网页终端 |
| **🔎 诊断工具** | `iperf3` · `mtr` · `CoreMark` · `htop` · `tcpdump` · `ethtool` |
| **💾 安装维护** | eMMC 安装 · A/B 双分区升级 · 备份与恢复 · 恢复出厂设置 |

> 🐳 **Docker**
>
> 自 R26 起，固件已集成 Docker 所需的内核依赖，未预装 Docker 服务和管理界面。请先确认存储空间充足，再按需安装 `dockerd` 和 `luci-app-dockerman`。

<br>

## 🔌 网络配置

- **默认 IP**：`192.168.2.253`
- **默认网关**：`192.168.2.1`
- **默认 DNS**：`192.168.2.1`

> 💡 如需修改以上设置，请在 LuCI 中打开 **网络 → 接口**，编辑 **LAN** 接口。旧版固件的默认地址请查看[对应版本的发布说明](https://github.com/spadesv/N1-ImmortalWrt/releases)。

<br>

## 💾 刷入 eMMC

> ⚠️ **警告**：安装将重新分区并**彻底清除 eMMC 中的原有系统、配置和数据**，包括共享分区中的文件。建议旧版用户先将配置和重要数据备份至其他设备，再使用 U 盘全新安装。

1. **准备镜像**：下载固件及 `SHA256SUMS`，校验 `.img.gz` 文件。
2. **U 盘引导**：使用 [Rufus](https://rufus.ie/zh/#download) 或 [Etcher](https://etcher.balena.io/#download-etcher) 等工具将镜像写入 U 盘，从 U 盘启动 N1 并确认系统运行正常。
3. **执行安装**：安装使用镜像中的出厂系统，默认保留现有底层引导。U 盘上修改的密码、配置及后装软件不会迁入 eMMC。通过 SSH 登录 N1，执行以下安装命令：
   
   ```bash
   ssh root@192.168.2.253
   emmc
   ```

4. **确认写入**：核对目标设备，输入 `yes` 确认（直接回车将取消安装）。写入前会检查 eMMC 容量和分区布局，检查未通过时将停止安装。
5. **切换引导**：执行 `poweroff` 关机，等待系统停止后断电，移除 U 盘，再重新上电启动。

*无需选择机型和文件系统：引导分区 `EMMC_BOOT` 采用 FAT32，两个系统分区 `EMMC_ROOTFS1`、`EMMC_ROOTFS2` 各占 1.5 GiB，剩余空间分配给共享分区 `EMMC_SHARED`。系统分区和共享分区均采用 Btrfs 文件系统。*

<br>

## 配置恢复

在 **系统 → 备份与更新** 中单击 **生成备份**，下载当前配置。需要确认备份范围时，切换到 **配置**，单击 **打开列表**。

恢复时单击 **上传备份**，核对文件列表后单击 **继续**。系统会保留本机的备份清单和挂载设置。恢复期间请保持供电，避免修改配置。

> 💡 如提示有文件不在备份清单中，或配置恢复未完成，请参阅[备份与配置迁移](docs/NOTES.md#备份与配置迁移)。

<br>

## 🔄 固件升级

如果 N1 已安装本项目固件，并从 eMMC 启动，就可以在网页上升级，无需重新刷写 U 盘。

网页升级支持同一版本的新构建，也支持同一稳定分支内的更新（如 `25.12.x`）。不支持跨分支升级或降级。升级不会重新分区，请确保分区布局兼容、空间充足。

**升级步骤**

1. 打开 **系统 → 备份与更新**，单击 **生成备份**，下载并保存配置文件。建议留一个能启动 N1 的 U 盘备用。
2. 从[发布页](https://github.com/spadesv/N1-ImmortalWrt/releases)下载本项目的 `.img.gz` 固件，**无需解压**。
3. 回到 **备份与更新** 页面，单击 **刷写固件**。在弹窗中选择是否勾选“保留设置并继续使用当前配置”。
   - **勾选（默认）**：保留当前配置、登录密码和服务启用状态。系统会重新安装你自行添加的软件包。若缺少软件包或依赖不兼容，升级会停止。
   - **取消勾选**：使用新固件的默认设置，不保留原配置、登录密码和自行安装的软件包。
4. 单击 **上传固件**，选择下载的 `.img.gz` 文件。校验通过后，单击 **继续** 开始升级。
5. 保持供电和网络连接，等待 N1 自动重启。保留设置时，用原地址和密码登录。取消勾选时，请访问新固件的默认管理地址，重新设置密码。

两种方式都会保留共享分区中的用户文件。升级时，系统先将新固件写入备用分区，校验通过后再从新系统启动。

**恢复出厂设置**

如果只想清除设置，保留当前固件版本，请在 **系统 → 备份与更新** 中单击 **执行重置**，确认后单击 **继续**。

重置会清除配置、登录密码和自行安装的软件包，保留共享分区中的用户文件。重启后，请使用当前固件的默认管理地址登录并设置密码。

> ⚠️ 如果提示 **启动文件校验失败**，请保持通电，**不要重启**。如果新系统无法启动，请用备用 U 盘启动，先备份重要数据，切勿执行 `emmc`。详见[故障排查与恢复指南](docs/NOTES.md#升级与恢复)。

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

#!/bin/zsh
# Read-only check of why an Android device may not load web pages or YouTube (the owner, 2026-11-18). Changes NOTHING on the device.
# Plug the device in (USB debugging on) and run:   scripts/android_net_check.sh        (or pass an adb serial as the first argument)
ADB=~/Library/Android/sdk/platform-tools/adb
SER=${1:-}
[ -z "$SER" ] && SER=$($ADB devices | awk 'NR>1 && $2=="device"{print $1}' | head -1)
[ -z "$SER" ] && { echo "No device connected (plug it in, unlock it once, allow USB debugging)."; exit 1; }
sh() { $ADB -s "$SER" shell "$@" 2>&1 | tr -d '\r'; }
echo "== Device: $(sh getprop ro.product.model)  Android $(sh getprop ro.build.version.release)   (serial hidden)"
echo "== Date/time on the device (a wrong clock breaks every secure page): $(sh date)"
echo "== Free storage on /data:"; sh df -h /data | tail -1
echo
echo "== Is the network itself OK? (Android's own 'validated' flag; NOT_VALIDATED means it thinks there is no internet)"
sh dumpsys connectivity | grep -E "NetworkAgentInfo.*(WIFI|VPN|CELLULAR)" | sed -E 's/(.{0,260}).*/\1/' | head -6
echo
echo "== VPN settings (Tailscale shows up here)"
echo "always-on VPN app: $(sh settings get secure always_on_vpn_app)   |   block connections without VPN: $(sh settings get secure always_on_vpn_lockdown)"
echo "VPN apps seen:"; sh dumpsys connectivity | grep -iE "VPN.*(tailscale|connected|vpn_)" | head -4
echo
echo "== DNS and proxy"
echo "Private DNS mode: $(sh settings get global private_dns_mode)   host: $(sh settings get global private_dns_specifier)"
echo "HTTP proxy: $(sh settings get global http_proxy)   global proxy host: $(sh settings get global global_http_proxy_host)"
echo "Wi-Fi DNS servers:"; sh dumpsys connectivity | grep -iE "DnsAddresses" | head -3
echo
echo "== Can it reach the internet? (ping an address, then a NAME: address ok + name fails = a DNS problem)"
sh ping -c 2 -W 3 1.1.1.1 | tail -2
sh ping -c 2 -W 3 www.google.com | tail -2
echo
echo "== The apps"
for p in com.android.chrome com.google.android.youtube com.google.android.webview com.tailscale.ipn com.echopersona.echo; do
  echo "$p: $(sh dumpsys package $p | grep -m1 versionName | tr -d ' ')  enabled: $(sh pm list packages -d | grep -c "$p") (1 = DISABLED)"
done
echo
echo "== How to read this"
echo "* 'NOT_VALIDATED', or the VPN line shown with the Wi-Fi line missing, or ping works by number but not by name -> a VPN or DNS issue (Tailscale could be involved)."
echo "* always-on VPN = Tailscale AND lockdown = 1: if Tailscale ever disconnects, ALL other traffic is blocked. Turn 'Block connections without VPN' off in Android Settings > Network > VPN > Tailscale (gear)."
echo "* Wrong date/time, almost no free storage, a disabled Chrome/WebView, or a proxy -> not Tailscale."
echo "* Decisive test: in the Tailscale app switch it off for a minute and try a web page and a YouTube video. If they load, Tailscale settings are the cause."

// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Panda Technologies. Part of Panda Remote, a modified RustDesk; see PANDA-NOTICE.
// Panda Remote Support — the single screen the customer sees.
//
//   [logo]  Panda Remote Support
//   Read these to your Panda Technologies technician
//   SESSION CODE   123 456 789
//   PASSWORD       48213097
//   [ Copy ]
//   ● Ready — waiting for your technician
//   [ End support ]
//   Panda Technologies Support: pandatechs.com/contact-us
//
// Used for the attended (support) and unattended (service) editions; the
// service edition hides the password (technicians get it from the address book).
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/desktop/pages/connection_page.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/models/server_model.dart';
import 'package:flutter_hbb/models/state_model.dart';
import 'package:get/get.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:window_manager/window_manager.dart';

import 'panda_brand.dart';

/// Content size of the home tab (the window adds the title bar on top).
const Size kPandaHomeSize = Size(420, 600);

class PandaSupportHome extends StatefulWidget {
  const PandaSupportHome({Key? key}) : super(key: key);

  @override
  State<PandaSupportHome> createState() => _PandaSupportHomeState();
}

class _PandaSupportHomeState extends State<PandaSupportHome> {
  final RxBool _copied = false.obs;

  @override
  void initState() {
    super.initState();
    // Upstream sizes incoming-only windows from this global.
    imcomingOnlyHomeSize = kPandaHomeSize;
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      await windowManager.setSize(getIncomingOnlyHomeSize());
      await windowManager.setTitle(PandaBrand.displayName);
    });
  }

  String _formatCode(String id) => id.trim();

  Future<void> _copy(ServerModel model) async {
    final code = model.serverId.text.replaceAll(' ', '');
    final pw = model.serverPasswd.text;
    final text = PandaBrand.isSupport
        ? 'Panda Remote session code: $code\nOne-time password: $pw'
        : 'Panda Remote device code: $code';
    await Clipboard.setData(ClipboardData(text: text));
    _copied.value = true;
    Future.delayed(const Duration(seconds: 2), () => _copied.value = false);
  }

  @override
  Widget build(BuildContext context) {
    return ChangeNotifierProvider.value(
      value: gFFI.serverModel,
      child: Consumer<ServerModel>(
        builder: (context, model, _) => Container(
          color: Colors.white,
          padding: const EdgeInsets.fromLTRB(28, 20, 28, 16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              // Keeps stateGlobal.svcStatus / videoConnCount updated (hidden).
              const Offstage(offstage: true, child: OnlineStatusWidget()),
              _header(),
              const SizedBox(height: 18),
              _sessionBanner(),
              Text(
                PandaBrand.isSupport
                    ? 'Read these to your ${PandaBrand.company} technician'
                    : 'Your ${PandaBrand.company} technician may ask for this code',
                textAlign: TextAlign.center,
                style: const TextStyle(
                    fontSize: 15, color: PandaBrand.ink, height: 1.3),
              ),
              const SizedBox(height: 16),
              _field('SESSION CODE', _formatCode(model.serverId.text)),
              if (PandaBrand.isSupport) ...[
                const SizedBox(height: 12),
                _field('ONE-TIME PASSWORD', model.serverPasswd.text),
              ],
              const SizedBox(height: 14),
              Obx(() => _copyButton(model)),
              const SizedBox(height: 14),
              _status(),
              const Spacer(),
              if (PandaBrand.isSupport) _endButton(),
              const SizedBox(height: 10),
              _footer(),
            ],
          ),
        ),
      ),
    );
  }

  Widget _header() => Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          PandaBrand.logo(size: 44),
          const SizedBox(width: 12),
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(PandaBrand.displayName,
                  style: const TextStyle(
                      fontSize: 20,
                      fontWeight: FontWeight.w700,
                      color: PandaBrand.ink)),
              const Text(PandaBrand.company,
                  style: TextStyle(fontSize: 12, color: PandaBrand.muted)),
            ],
          ),
        ],
      );

  /// Red "session active" banner while a technician is connected.
  Widget _sessionBanner() => Obx(() {
        final active = stateGlobal.videoConnCount.value > 0;
        if (!active) return const SizedBox(height: 0);
        return Container(
          margin: const EdgeInsets.only(bottom: 14),
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: PandaBrand.red,
            borderRadius: BorderRadius.circular(8),
          ),
          child: const Row(
            children: [
              Icon(Icons.screen_share, color: Colors.white, size: 20),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'A Panda Technologies technician is connected to this computer.',
                  style: TextStyle(color: Colors.white, fontSize: 13),
                ),
              ),
            ],
          ),
        );
      });

  Widget _field(String label, String value) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
        decoration: BoxDecoration(
          color: Colors.white,
          border: Border.all(color: PandaBrand.line),
          borderRadius: BorderRadius.circular(10),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Container(width: 3, height: 12, color: PandaBrand.red),
              const SizedBox(width: 6),
              Text(label,
                  style: const TextStyle(
                      fontSize: 11,
                      letterSpacing: 1.2,
                      fontWeight: FontWeight.w600,
                      color: PandaBrand.muted)),
            ]),
            const SizedBox(height: 4),
            SelectableText(
              value.isEmpty ? '…' : value,
              style: const TextStyle(
                fontSize: 32,
                fontWeight: FontWeight.w700,
                letterSpacing: 2,
                color: PandaBrand.ink,
                fontFeatures: [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ),
      );

  Widget _copyButton(ServerModel model) => SizedBox(
        height: 44,
        child: ElevatedButton.icon(
          style: ElevatedButton.styleFrom(
            backgroundColor: PandaBrand.red,
            foregroundColor: Colors.white,
            elevation: 0,
            shape:
                RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
          ),
          onPressed: () => _copy(model),
          icon: Icon(_copied.value ? Icons.check : Icons.copy, size: 18),
          label: Text(_copied.value ? 'Copied' : 'Copy',
              style:
                  const TextStyle(fontSize: 16, fontWeight: FontWeight.w600)),
        ),
      );

  Widget _status() => Obx(() {
        final s = stateGlobal.svcStatus.value;
        final active = stateGlobal.videoConnCount.value > 0;
        late final Color c;
        late final String t;
        if (active) {
          c = PandaBrand.red;
          t = 'Connected — your technician can see your screen';
        } else if (s == SvcStatus.ready) {
          c = PandaBrand.ok;
          t = 'Ready — waiting for your technician';
        } else if (s == SvcStatus.connecting) {
          c = const Color(0xFFF59E0B);
          t = 'Connecting to Panda Technologies…';
        } else {
          c = PandaBrand.muted;
          t = 'Not connected — check your internet connection';
        }
        return Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Container(
                width: 9,
                height: 9,
                decoration: BoxDecoration(color: c, shape: BoxShape.circle)),
            const SizedBox(width: 8),
            Flexible(
              child: Text(t,
                  style: const TextStyle(fontSize: 13, color: PandaBrand.ink)),
            ),
          ],
        );
      });

  Widget _endButton() => SizedBox(
        height: 40,
        child: OutlinedButton(
          style: OutlinedButton.styleFrom(
            foregroundColor: PandaBrand.red,
            side: const BorderSide(color: PandaBrand.red),
            shape:
                RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
          ),
          onPressed: PandaBrand.quit,
          child: const Text('End support and close'),
        ),
      );

  void _showLicenses() => showDialog(
        context: context,
        builder: (ctx) => AlertDialog(
          title: const Text('Open-source licenses'),
          content: const SizedBox(
              width: 360,
              child: Text(PandaBrand.legalNotice,
                  style: TextStyle(fontSize: 13, height: 1.35))),
          actions: [
            TextButton(
                onPressed: () => launchUrl(Uri.parse(PandaBrand.sourceUrl)),
                child: const Text('View source')),
            TextButton(
                onPressed: () => Navigator.of(ctx).pop(),
                child: const Text('Close')),
          ],
        ),
      );

  Widget _footer() => Column(children: [
        _supportLink(),
        const SizedBox(height: 4),
        Row(mainAxisAlignment: MainAxisAlignment.center, children: [
          Text('v${PandaBrand.version}  \u00b7  ',
              style: const TextStyle(fontSize: 10, color: PandaBrand.muted)),
          InkWell(
            onTap: _showLicenses,
            child: const Text('Open-source licenses',
                style: TextStyle(fontSize: 10, color: PandaBrand.muted)),
          ),
        ]),
      ]);

  Widget _supportLink() => Center(
        child: InkWell(
          onTap: () => launchUrl(Uri.parse(PandaBrand.supportUrl)),
          child: const Text.rich(
            TextSpan(children: [
              TextSpan(
                  text: '${PandaBrand.company} Support: ',
                  style: TextStyle(color: PandaBrand.muted)),
              TextSpan(
                  text: PandaBrand.supportUrlLabel,
                  style: TextStyle(
                      color: PandaBrand.red,
                      decoration: TextDecoration.underline)),
            ]),
            style: TextStyle(fontSize: 12),
          ),
        ),
      );
}

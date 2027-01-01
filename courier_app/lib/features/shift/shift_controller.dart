import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/providers.dart';
import '../../core/api.dart';
import '../../core/config.dart';
import '../auth/session.dart';
import 'location_source.dart';

enum ShiftPhase { loading, offline, switching, online, notApproved }

class ShiftState {
  const ShiftState({
    required this.phase,
    this.message,
    this.problem,
    this.lastSentAt,
    this.connectionTrouble = false,
    this.suspended = false,
  });

  final ShiftPhase phase;
  final String? message; // a sentence for the courier, when something needs saying
  final LocationProblem? problem; // what stops location, so the screen can offer to fix it
  final DateTime? lastSentAt;
  final bool connectionTrouble; // online, but the last position could not be sent
  final bool suspended; // not approved because an admin suspended the account

  bool get online => phase == ShiftPhase.online;

  ShiftState copyWith({
    ShiftPhase? phase,
    String? message,
    LocationProblem? problem,
    DateTime? lastSentAt,
    bool? connectionTrouble,
    bool clearMessage = false,
    bool clearProblem = false,
    bool? suspended,
  }) =>
      ShiftState(
        phase: phase ?? this.phase,
        message: clearMessage ? null : message ?? this.message,
        problem: clearProblem ? null : problem ?? this.problem,
        lastSentAt: lastSentAt ?? this.lastSentAt,
        connectionTrouble: connectionTrouble ?? this.connectionTrouble,
        suspended: suspended ?? this.suspended,
      );
}

/// The courier's shift: online or offline on the server, and, while online, the phone's position sent every
/// [positionInterval], with the screen off and the app in the background too.
///
/// Going offline stops the sharing: here, on the courier site (the next position gets 409), or by an admin's
/// suspension. The exception is an order in hand: its position is shared until it is delivered, when the server
/// refuses the next one. A signed-out token (401) signs the app out.
class ShiftController extends Notifier<ShiftState> {
  StreamSubscription<Fix>? _watch;
  Timer? _keepAlive;
  Fix? _last;
  DateTime? _attemptedAt; // the last position we tried to send, delivered or not
  bool _sending = false;
  Future<void>? _starting; // one start at a time: the build and a resume can both ask, and prepare() shows dialogs

  @override
  ShiftState build() {
    ref.onDispose(_stopSharing);
    Future.microtask(refresh);
    return const ShiftState(phase: ShiftPhase.loading);
  }

  CourierApi get _api => ref.read(apiProvider);
  LocationSource get _source => ref.read(locationSourceProvider);

  /// Ask the server where we stand; resume sharing if the courier is online (after a restart, for example).
  Future<void> refresh() async {
    await ref.read(sessionProvider.notifier).reload();
    try {
      final now = await _api.onlineState();
      state = state.copyWith(suspended: now.status == 'suspended');
      if (!now.mayGoOnline && !now.online) {
        final message = _notApproved(now.status);
        if (now.onDelivery) {
          await _startSharing(ShiftPhase.notApproved, '$message $_carrying');
        } else {
          _stopSharing();
          state = ShiftState(phase: ShiftPhase.notApproved, message: message, suspended: state.suspended);
        }
        return;
      }
      if (now.online) {
        await _startSharing();
      } else if (now.onDelivery) {
        await _startSharing(ShiftPhase.offline, _carrying);
      } else {
        _stopSharing();
        state = state.copyWith(phase: ShiftPhase.offline, connectionTrouble: false);
      }
    } on ApiException catch (e) {
      await _failed(e, fallback: ShiftPhase.offline);
    }
  }

  Future<void> goOnline() async {
    if (state.phase == ShiftPhase.switching) return;
    state = state.copyWith(phase: ShiftPhase.switching, clearMessage: true, clearProblem: true);
    final problem = await _source.prepare();
    if (problem != null) {
      state = ShiftState(phase: ShiftPhase.offline, problem: problem, message: _problemText(problem));
      return;
    }
    try {
      await _api.setOnline(true);
    } on ApiException catch (e) {
      if (e.status == 403) {
        state = ShiftState(phase: ShiftPhase.notApproved, message: e.message);
        return;
      }
      await _failed(e, fallback: ShiftPhase.offline);
      return;
    }
    await _startSharing();
  }

  Future<void> goOffline() async {
    if (state.phase == ShiftPhase.switching) return;
    state = state.copyWith(phase: ShiftPhase.switching, clearMessage: true);
    try {
      await _api.setOnline(false);
    } on ApiException catch (e) {
      // still online on the server: keep sharing, so the admin map does not lose a courier who can get offers
      await _failed(e, fallback: ShiftPhase.online);
      return;
    }
    await refresh(); // stops the sharing, unless an order in hand still needs it
  }

  /// Before signing out: go offline on the server and stop the service.
  Future<void> endShift() async {
    _stopSharing();
    try {
      await _api.setOnline(false);
    } on ApiException {
      // the server switches a courier off on its own once the token is gone from every place
    }
  }

  Future<void> openSettings() async {
    final problem = state.problem;
    if (problem != null) await _source.openSettings(problem);
  }

  // --- sharing ---------------------------------------------------------------------------------------------
  static const _carrying = 'Your location is still shared until you deliver the order you are carrying.';

  Future<void> _startSharing([ShiftPhase phase = ShiftPhase.online, String? message]) =>
      _starting ??= _start(phase, message).whenComplete(() => _starting = null);

  Future<void> _start(ShiftPhase phase, String? message) async {
    final problem = await _source.prepare();
    if (problem != null) {
      // online on the server but no location: offers will not count this courier as near
      state = ShiftState(phase: phase, problem: problem, message: _problemText(problem), suspended: state.suspended);
      return;
    }
    state = state.copyWith(phase: phase, message: message, clearMessage: message == null, clearProblem: true);
    if (_watch != null) return;
    _watch = _source.watch().listen((fix) {
      _last = fix;
      if (_due) _send(fix); // an iPhone reports every second or so
    }, onError: (Object _) {
      state = state.copyWith(message: 'We cannot find your position. Check that location is on.');
    });
    // a courier standing still may get no new fix: repeat the last one so the map does not call them lost
    // checked often, sent when [positionInterval] has passed, so a still courier is never more than a few seconds late
    _keepAlive = Timer.periodic(keepAliveTick, (_) {
      final last = _last;
      if (last != null && _due) _send(last);
    });
  }

  void _stopSharing() {
    _watch?.cancel();
    _watch = null;
    _keepAlive?.cancel();
    _keepAlive = null;
    _last = null;
    _attemptedAt = null;
  }

  /// A second early counts, so a phone reporting just before the interval is not left waiting for the next one.
  bool get _due {
    final at = _attemptedAt;
    return at == null || ref.read(clockProvider)().difference(at) >= positionInterval - const Duration(seconds: 1);
  }

  Future<void> _send(Fix fix) async {
    if (_sending || _watch == null) return;
    _sending = true;
    _attemptedAt = ref.read(clockProvider)();
    try {
      await _api.sendPosition(fix.lat, fix.lng, accuracy: fix.accuracy);
      // offline or suspended but still carrying: the sentence saying why stays on screen
      state = state.copyWith(lastSentAt: ref.read(clockProvider)(), connectionTrouble: false, clearMessage: state.online);
    } on ApiException catch (e) {
      if (e.offline) {
        _stopSharing();
        state = const ShiftState(
            phase: ShiftPhase.offline, message: 'You are offline now, so your location is no longer shared.');
      } else if (e.signedOut) {
        _stopSharing();
        await ref.read(sessionProvider.notifier).expired();
      } else {
        state = state.copyWith(connectionTrouble: true); // keep trying: the next fix comes in seconds
      }
    } finally {
      _sending = false;
    }
  }

  Future<void> _failed(ApiException e, {required ShiftPhase fallback}) async {
    if (e.signedOut) {
      _stopSharing();
      await ref.read(sessionProvider.notifier).expired();
      return;
    }
    state = state.copyWith(phase: fallback, message: e.message);
  }

  static String _problemText(LocationProblem problem) => switch (problem) {
        LocationProblem.serviceOff => 'Turn on location on your phone to share where you are.',
        LocationProblem.denied => 'Allow location for Kigali Eats so we can offer you orders nearby.',
        LocationProblem.deniedForever =>
          'Location is blocked for Kigali Eats. Allow it in the phone settings, then come back.',
      };

  static String _notApproved(String status) => switch (status) {
        'suspended' => 'Your courier account is suspended, so you cannot go online. Contact Kigali Eats support.',
        'banned' => 'Your courier account is closed.',
        _ => 'Your courier application is still being checked. You can go online once it is approved.',
      };
}

final shiftProvider = NotifierProvider<ShiftController, ShiftState>(ShiftController.new);

{ self }:
{ lib, config, pkgs, ... }:
let
  cfg = config.services.oni-lab;
  worker = self.packages.${pkgs.stdenv.hostPlatform.system}.worker;
in {
  options.services.oni-lab = {
    enable = lib.mkEnableOption "ONI local experiment queue";
    user = lib.mkOption { type = lib.types.str; };
    advise = lib.mkEnableOption "local Codex advice for blocked or failed tests";
    gameDir = lib.mkOption { type = lib.types.str; default = ""; };
  };
  config = lib.mkIf cfg.enable {
    systemd.user.services.oni-lab = {
      description = "ONI experiment queue";
      unitConfig.ConditionUser = cfg.user;
      environment = {
        ONI_GAME_DIR = cfg.gameDir;
        ONI_ADVISE = if cfg.advise then "1" else "0";
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${worker}/bin/oni-worker";
        TimeoutStartSec = "30min";
        MemoryMax = "8G";
        CPUQuota = "400%";
        UMask = "0077";
        NoNewPrivileges = true;
      };
    };
    systemd.user.timers.oni-lab = {
      wantedBy = [ "timers.target" ];
      unitConfig.ConditionUser = cfg.user;
      timerConfig = { OnStartupSec = "1min"; OnUnitInactiveSec = "5min"; };
    };
  };
}

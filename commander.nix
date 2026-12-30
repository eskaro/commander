{ pkgs ? import <nixpkgs> {} }:
let
  py = pkgs.python3.withPackages (p: [ p.pygobject3 ]);
  giPkgs = [
    pkgs.glib.out pkgs.gdk-pixbuf pkgs.graphene pkgs.harfbuzz pkgs.pango.out
    pkgs.gtk4 pkgs.librsvg pkgs.gobject-introspection pkgs.libadwaita
    pkgs.gsettings-desktop-schemas
  ];
  typelib = pkgs.lib.makeSearchPath "lib/girepository-1.0" giPkgs;
  runtimePath = pkgs.lib.makeBinPath [
    pkgs.zip pkgs.unzip pkgs.coreutils pkgs.xdg-utils pkgs.util-linux
  ];
  gstPath = pkgs.lib.concatStringsSep ":" [
    "${pkgs.gst_all_1.gstreamer}/lib/gstreamer-1.0"
    "${pkgs.gst_all_1.gst-plugins-base}/lib/gstreamer-1.0"
    "${pkgs.gst_all_1.gst-plugins-good}/lib/gstreamer-1.0"
    "${pkgs.gst_all_1.gst-plugins-bad}/lib/gstreamer-1.0"
    "${pkgs.gst_all_1.gst-libav}/lib/gstreamer-1.0"
  ];
in
pkgs.stdenv.mkDerivation {
  pname = "commander";
  version = "0.1.1";
  src = ./.;

  nativeBuildInputs = [ pkgs.makeWrapper ];

  buildInputs = [
    py
    pkgs.gtk4 pkgs.libadwaita pkgs.glib pkgs.gdk-pixbuf pkgs.librsvg
    pkgs.gobject-introspection pkgs.adwaita-icon-theme
    pkgs.gst_all_1.gstreamer pkgs.gst_all_1.gst-plugins-base
    pkgs.gst_all_1.gst-plugins-good pkgs.gst_all_1.gst-plugins-bad pkgs.gst_all_1.gst-libav
    pkgs.zip pkgs.unzip pkgs.coreutils pkgs.xdg-utils pkgs.util-linux
  ];

  installPhase = ''
    runHook preInstall

    mkdir -p "$out/share/commander" "$out/bin" \
             "$out/share/applications" \
             "$out/share/icons/hicolor/scalable/apps"

    cp -r src/commander "$out/share/commander/"
    ${py}/bin/python3 -m compileall -q --invalidation-mode unchecked-hash \
      "$out/share/commander/commander"

    install -Dm644 data/icons/*.svg -t "$out/share/icons/hicolor/scalable/apps/"
    install -Dm644 data/dev.hermes.Commander.svg \
      "$out/share/icons/hicolor/scalable/apps/dev.hermes.Commander.svg"
    install -Dm644 data/dev.hermes.Commander.desktop \
      "$out/share/applications/dev.hermes.Commander.desktop"

    makeWrapper ${py}/bin/python3 $out/bin/commander \
      --prefix PYTHONPATH : "$out/share/commander" \
      --prefix GI_TYPELIB_PATH : "${typelib}" \
      --prefix XDG_DATA_DIRS : "${pkgs.gsettings-desktop-schemas}/share:${pkgs.adwaita-icon-theme}/share:${pkgs.gtk4}/share" \
      --prefix GSETTINGS_SCHEMA_DIR : "${pkgs.gsettings-desktop-schemas}/share/glib-2.0/schemas" \
      --prefix GST_PLUGIN_PATH_1_0 : "${gstPath}" \
      --prefix GST_PLUGIN_PATH : "${gstPath}" \
      --prefix PATH : "${runtimePath}" \
      --add-flags "-m commander.main"

    runHook postInstall
  '';

  meta = with pkgs.lib; {
    description = "Коммандер — двухпанельный файловый менеджер (GTK4, libadwaita)";
    license = licenses.mit;
    platforms = platforms.linux;
    mainProgram = "commander";
  };
}

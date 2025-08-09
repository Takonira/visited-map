#!/usr/bin/env python
# coding: utf-8

# In[5]:


# app.py
# Flask + Folium で GPX を読み、Exif付写真をルート上に表示するWebアプリ
# - GPXは Cドライブのフォルダ（GPX_BASE_FOLDER）内の交通手段別フォルダを検索
# - 写真は DドライブのPHOTO_BASE_FOLDER 配下の 年/月/日 フォルダを参照
# - GPXファイル名から日付を抽出して該当日付フォルダを探す
# - そのフォルダ内の画像をすべて調べ、ExifのGPSがある写真だけを撮影位置にマーカーで配置
# - マーカーは hover (mouseover) で popup を開き、mouseout で閉じる挙動を付与

import os
import re
import gpxpy
import folium
from flask import Flask, render_template_string, send_from_directory
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

# -------------------------
# 設定（必要なら絶対パスを変更）
# -------------------------
# GPXが置かれているルート（交通手段ごとにサブフォルダを作る）
GPX_BASE_FOLDER = r"D:\py\Visited_map\gpx_data"    # ← 必要なら変更してください

# 写真が保存されているルート（年/月/日構造）
PHOTO_BASE_FOLDER = r"D:\写真"       # ← 必要なら変更してください

# 交通手段と色の対応（表示色はここで変更可）
TRANSPORT_COLORS = {
    "Walk": "green",
    "Bicycle": "blue",
    "Car": "red",
    "Train": "purple",
    "Bus": "orange",
    "Ship": "cadetblue",
    "Plane": "black",
    "Run": "pink"
}

# -------------------------
# Flask 初期化
# -------------------------
app = Flask(__name__)

# -------------------------
# Exif (GPS) を読み取る補助関数
# -------------------------
def get_exif_data(image_path):
    """
    Pillow を使って画像の EXIF 情報を辞書として取り出す。
    - GPSInfo はネストした辞書として 'GPSInfo' キーに格納する。
    - 例外時は空辞書を返す（Exifがない、画像が壊れている等を考慮）
    """
    try:
        img = Image.open(image_path)
        exif_raw = img._getexif()
        if not exif_raw:
            return {}
        exif = {}
        for tag, val in exif_raw.items():
            decoded = TAGS.get(tag, tag)
            if decoded == "GPSInfo":
                gps = {}
                # GPSInfo内部のキーもタグ名に変換
                for tkey, tval in val.items():
                    sub_decoded = GPSTAGS.get(tkey, tkey)
                    gps[sub_decoded] = tval
                exif["GPSInfo"] = gps
            else:
                exif[decoded] = val
        return exif
    except Exception:
        # 何かの理由で読み込めなければ空辞書
        return {}

def to_float_rational(r):
    """
    PillowのIFDRational など、様々な型に対応して float 値を返す。
    - r が (num, den) 形式のタプルの場合は num/den
    - r が IFDRational や Fraction/Decimal の場合は float(r)
    - それ以外は float(r) を試す
    """
    try:
        # r がシーケンス (num, den) の場合（古い形式）
        if isinstance(r, (list, tuple)) and len(r) == 2:
            return float(r[0]) / float(r[1])
        # Pillow の IFDRational などは float() で変換できる
        return float(r)
    except Exception:
        return None

def get_lat_lon_from_exif(exif_data):
    """
    exif_data から緯度・経度を取り出して (lat, lon) を返す。
    - 存在しない場合は (None, None)
    - 上で定義した to_float_rational を使って型差を吸収
    """
    if "GPSInfo" not in exif_data:
        return None, None
    gps = exif_data["GPSInfo"]

    # 必要なキーがあるか確認
    lat_vals = gps.get("GPSLatitude")
    lat_ref = gps.get("GPSLatitudeRef")
    lon_vals = gps.get("GPSLongitude")
    lon_ref = gps.get("GPSLongitudeRef")
    if not lat_vals or not lat_ref or not lon_vals or not lon_ref:
        return None, None

    # 緯度・経度の度分秒を float に変換
    try:
        d = to_float_rational(lat_vals[0])
        m = to_float_rational(lat_vals[1])
        s = to_float_rational(lat_vals[2])
        if d is None or m is None or s is None:
            return None, None
        lat = d + (m / 60.0) + (s / 3600.0)
        if str(lat_ref).upper() != "N":
            lat = -lat

        d = to_float_rational(lon_vals[0])
        m = to_float_rational(lon_vals[1])
        s = to_float_rational(lon_vals[2])
        if d is None or m is None or s is None:
            return None, None
        lon = d + (m / 60.0) + (s / 3600.0)
        if str(lon_ref).upper() != "E":
            lon = -lon

        return lat, lon
    except Exception:
        return None, None

# -------------------------
# GPX 読み込み
# -------------------------
def load_gpx_tracks():
    """
    TRANSPORT_COLORS に定義した各交通手段のフォルダを探索して、
    各 .gpx ファイルを gpxpy.parse で読み込む。
    戻り値は [(gpx, transport_key, color, filename, fullpath), ...]
    のリスト。
    """
    tracks = []
    for transport, color in TRANSPORT_COLORS.items():
        folder = os.path.join(GPX_BASE_FOLDER, transport)
        if not os.path.isdir(folder):
            # フォルダが無ければスキップ（任意で作成しておく）
            continue
        for fname in os.listdir(folder):
            if fname.lower().endswith(".gpx"):
                full = os.path.join(folder, fname)
                try:
                    with open(full, "r", encoding="utf-8") as f:
                        gpx = gpxpy.parse(f)
                        tracks.append((gpx, transport, color, fname, full))
                except Exception as e:
                    # 読み込み失敗はログ出力してスキップ
                    print(f"Failed to parse GPX {full}: {e}")
                    continue
    return tracks

# -------------------------
# GPXファイル名から日付フォルダを探して写真を列挙
# -------------------------
def photos_for_gpx_filename(gpx_filename):
    """
    GPXファイル名(例: '2025年6月15日13時55分.gpx') から日付を抽出して
    PHOTO_BASE_FOLDER/YYYY/M月/D の配下の画像ファイル一覧を返す。
    返す形式は [(photo_full_path, year, month_str, day_str), ...]
    - 日付フォルダがなければ空リストを返す
    """
    # ここは「YYYY年M月D日」だけを抽出する正規表現（時間は無視）
    m = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日", gpx_filename)
    if not m:
        return []
    year, month, day = m.groups()
    # 月のフォルダ名は「6月」のような形式で保存されている前提
    month_folder = f"{int(month)}月"
    day_folder = f"{int(day)}"
    target_folder = os.path.join(PHOTO_BASE_FOLDER, year, month_folder, day_folder)
    photos = []
    if os.path.exists(target_folder) and os.path.isdir(target_folder):
        for fn in os.listdir(target_folder):
            if fn.lower().endswith((".jpg", ".jpeg", ".png")):
                photos.append((os.path.join(target_folder, fn), year, month_folder, day_folder))
    return photos

# -------------------------
# 地図生成（Folium） — Marker の popup は HTML を埋め込む
# -------------------------
def create_folium_map():
    """
    - GPX を読み込み、ルートを PolyLine で描く
    - 対応する写真フォルダがあれば、各写真ファイルのEXIFから緯度経度を取り出し、
      緯度経度が取れた写真だけをその位置にマーカー（カメラアイコン）で配置する
    - マーカーは popup に画像を含み、マウス hover で開くように JS を後から追加する
    """
    # 初期表示位置（日本付近）・ズームは必要に応じて変えてください
    m = folium.Map(location=[35.0, 135.0], zoom_start=5)

    # すべてのGPXトラックを走査
    tracks = load_gpx_tracks()
    for gpx, transport, color, fname, fullpath in tracks:
        # GPX内の全トラック・セグメントを PolyLine で描画
        for track in gpx.tracks:
            for segment in track.segments:
                coords = [(p.latitude, p.longitude) for p in segment.points]
                if len(coords) >= 2:
                    folium.PolyLine(coords, color=color, weight=4, opacity=0.8,
                                    tooltip=f"{transport} - {fname}").add_to(m)

        # GPX 名から同日の写真フォルダを探し、写真ごとにExifから座標を取り表示
        photos = photos_for_gpx_filename(fname)
        for photo_path, year, month_folder, day_folder in photos:
            exif = get_exif_data(photo_path)
            latlon = get_lat_lon_from_exif(exif)
            if latlon and latlon[0] is not None:
                lat, lon = latlon
                # ブラウザからアクセスできる URL を作る： /photos/<relpath>
                # relpath は年/月/day/filename の形式（OSの区切りを / に直す）
                rel = os.path.relpath(photo_path, PHOTO_BASE_FOLDER).replace("\\", "/")
                img_url = f"/photos/{rel}"
                # Popup HTML（画像を幅200で表示。max_width でポップアップの最大幅を制限）
                popup_html = f'<img src="{img_url}" width="260" style="display:block; max-width:260px; height:auto;">'
                # マーカーを作成（カメラ風アイコン）
                marker = folium.Marker(
                    location=[lat, lon],
                    icon=folium.Icon(icon="camera", prefix="fa", color="darkgreen"),
                    popup=folium.Popup(popup_html, max_width=270),
                    tooltip=os.path.basename(photo_path)
                )
                # マーカーをマップに追加
                marker.add_to(m)

    # ---- hover で popup を開閉するための JS を追加 ----
    # Folium が生成する地図には map_xxx という変数名が付くため、windowオブジェクトから map_ で始まるものを探し、
    # その map 上のすべてのレイヤー（eachLayer）をチェックして Marker かつ popup を持つものに mouseover/mouseout をバインドします。
    hover_js = """
    <script>
    (function(){
      try {
        for (var k in window) {
          if (k.indexOf('map_') === 0) {
            var map = window[k];
            map.eachLayer(function(layer){
              // Leaflet の Marker クラスかつ popup を持っているもの
              if (layer instanceof L.Marker && layer.getPopup && layer.getPopup()) {
                layer.on('mouseover', function(e){ this.openPopup(); });
                layer.on('mouseout', function(e){ this.closePopup(); });
              }
            });
          }
        }
      } catch (e) {
        console.log("hover binding error:", e);
      }
    })();
    </script>
    """
    # folium の HTML にこのスクリプトを埋め込む方法として、Map.get_root().html.add_child を使う
    from branca.element import Element
    m.get_root().html.add_child(Element(hover_js))

    return m

# -------------------------
# 静的ルート：写真を配信する
# -------------------------
@app.route("/photos/<path:relpath>")
def serve_photo(relpath):
    """
    /photos/<year>/<month>/<day>/<filename> のような URL で
    PHOTO_BASE_FOLDER 配下のファイルを安全に配信する
    """
    # relpath がディレクトリ上に飛び出さないような安全チェック
    safe_path = os.path.normpath(os.path.join(PHOTO_BASE_FOLDER, relpath))
    # 必ず PHOTO_BASE_FOLDER 以下になることを確認
    if not safe_path.startswith(os.path.normpath(PHOTO_BASE_FOLDER)):
        # 安全でないアクセスは拒否（404）
        return "Not found", 404
    directory = os.path.dirname(safe_path)
    filename = os.path.basename(safe_path)
    return send_from_directory(directory, filename)

# -------------------------
# ルート：地図ページ
# -------------------------
@app.route("/")
def index():
    """
    地図を生成して HTML テンプレートに埋め込み表示する
    (Flask の render_template_string を使って簡単に実装)
    """
    # Folium 地図を作る
    m = create_folium_map()
    # folium の _repr_html_() は必要な CSS/JS を含む iframe の HTML を返す
    map_html = m._repr_html_()
    # シンプルなテンプレートに埋め込む
    return render_template_string("""
    <!doctype html>
    <html lang="ja">
    <head>
      <meta charset="utf-8">
      <title>GPX Map Viewer</title>
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <style>
        body { margin:0; padding:0; font-family: Arial, Helvetica, sans-serif; }
        h1 { text-align:center; padding:10px 0; }
        #map { width:100%; height:80vh; }
        .legend { padding:10px; }
      </style>
    </head>
    <body>
      <h1>GPX Map (Routes & GPS Photos)</h1>
      <div class="legend">
        <!-- 交通手段と色の凡例を自動生成 -->
        {% for t, c in transport_items %}
          <span style="display:inline-block; margin-right:12px;">
            <svg width="12" height="12"><rect width="12" height="12" style="fill:{{c}};stroke:#000;stroke-width:0.2" /></svg>
            {{t}}
          </span>
        {% endfor %}
      </div>
      <div id="map">{{ map_html|safe }}</div>
      <p style="text-align:center; font-size:0.9em; color:#666;">写真はExifのGPS情報があるもののみ表示されます。</p>
    </body>
    </html>
    """, map_html=map_html, transport_items=TRANSPORT_COLORS.items())

# -------------------------
# アプリ起動
# -------------------------
if __name__ == "__main__":
    # デバッグ中は True にして詳細なエラーを見られるが、開発用サーバーなので公開環境では使わないでください
    app.run(debug=True, port=5000)


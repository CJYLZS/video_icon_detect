"""项目路径和算法常量（合并自 paths.py + 各处散落常量）。"""

from pathlib import Path

# ---- 项目根目录 ----
ROOT = Path(__file__).resolve().parent.parent.parent

# ---- FFmpeg ----
_FFMPEG_BIN = ROOT / "tools" / "ffmpeg-8.1.1-essentials_build" / "bin"
FFMPEG = _FFMPEG_BIN / "ffmpeg.exe"
FFPROBE = _FFMPEG_BIN / "ffprobe.exe"

# ---- 路径 ----
TEMPLATE_DIR = ROOT / "template"
DEFAULT_VIDEO = ROOT / "test.mp4"
OUTPUT_DIR = ROOT / "output"
ROI_CHECK_DIR = OUTPUT_DIR / "roi_check"
CLIPS_DIR = OUTPUT_DIR / "clips"
VIDEO_INDEX_DIR = OUTPUT_DIR / "video_index"

# ---- 模板文件路径 ----
DEFAULT_TEMPLATE_BIN = TEMPLATE_DIR / "knockdown_bin.png"
DEFAULT_TEMPLATE_GRAY = TEMPLATE_DIR / "knockdown_gray.png"
DEFAULT_TEMPLATE_COLOR = TEMPLATE_DIR / "knockdown_color.jpg"
DEFAULT_TEMPLATE_META = TEMPLATE_DIR / "knockdown_meta.json"

# ---- 分类器路径 ----
CLASSIFIER_PATH = TEMPLATE_DIR / "icon_classifier.pt"
CLASSIFIER_INPUT_CHANNELS = 1
CLASSIFIER_INPUT_BASE_W = 96

# ---- 检测 ROI 参数 ----
DETECT_ROI_CX = 0.50
DETECT_ROI_CY = 0.555
DETECT_ROI_W = 0.04
DETECT_ROI_H = 0.03
BIN_THRESH = 205

# ---- 检测阈值 ----
DEFAULT_MATCH_THRESH = 0.75
DEFAULT_CLS_THRESH = 0.8
# 主流程默认采样率：解码成本按解码帧算、与采样率无关，采样只增加逐帧计算。
# 60fps 覆盖源视频的每一帧（源为 60fps），击倒图标起点误差 ≤16.7ms，500s 素材
# 整片判定约 95s（30fps 约 81s、10fps 约 77s）。
DEFAULT_SAMPLE_FPS = 60.0

# ---- 剪辑 ----
TAIL_APPEND_SEC = 20.0
FIXED_DURATION_ACCEPT_MIN = 2.5
FIXED_DURATION_ACCEPT_MAX = 3.0
# 固定时长模式默认开启：168 帧 = 2.8s @ 60fps（配合默认 --output-fps 60）
DEFAULT_FIXED_DURATION_FRAMES = 168

# ---- 节拍（BPM 量化）----
# BGM（data/bgm.wav，90.00 bpm 实测）就是 90 bpm，不做变速。
# 一个拍组 4 拍 = 2.666667s（输出时间轴），配 2.8s 源长度即得倍速 1.05。
DEFAULT_BPM = 90.0
DEFAULT_BEATS = 4
# BGM 的重拍（小节第 1 拍）在素材内的位置与每小节拍数：
# data/bgm.wav 的第一个重拍落在素材第 0.6527s（开头有约 1 拍前奏，首样本非零），
# 之后每 4 拍（= 一小节 = 2.666667s）一次，全程恒定。
# 第一阶段据此补"片头相位垫片"，让击杀踩在重拍上（montage/beats.head_phase_pad）。
# 换曲子必须重测这两个值：重拍位置决定垫片长度，拍数决定垫片周期。
BGM_DOWNBEAT_SEC = 0.6527
BGM_BEATS_PER_BAR = 4

# ---- 导弹检测 ----
MISSILE_ROI_X1 = 0.40
MISSILE_ROI_X2 = 0.60
MISSILE_ROI_Y1 = 0.13
MISSILE_ROI_Y2 = 0.20
MISSILE_KEYWORD = "后自动引爆"
MISSILE_PAD_BEFORE = 7.0
MISSILE_PAD_AFTER = 4.0
MIN_WHITE_PIXELS = 500

# ---- 视频 ----
VIDEO_SUFFIXES = frozenset(
    {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".m4v", ".ts", ".wmv"}
)


def list_videos_in_dir(directory: Path) -> list[Path]:
    if not directory.is_dir():
        raise NotADirectoryError(f"不是目录: {directory}")
    return sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES),
        key=lambda p: p.name.lower(),
    )

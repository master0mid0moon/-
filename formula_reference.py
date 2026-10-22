"""Readable mathematical reference for the local sunset post-processing model.

The reference explains existing calculations; importing it does not fetch weather
or evaluate a forecast. Weather-provider equations below are explicitly schematic.
"""
from __future__ import annotations

from copy import deepcopy

REVIEWED_DATE = "2026-10-22"
REFERENCE_VERSION = "2.4"

SOURCES = {
    "icon": ("ICON 官方 2026.04 大气动力与物理说明", "https://docs.icon-model.org/2026.04/documentation/atmosphere/atmosphere.html"),
    "icon_tutorial": ("DWD: Working with the ICON Model (2025)", "https://doi.org/10.5676/DWD_pub/nwv/icon_tutorial2025"),
    "dwd_parameters": ("DWD GRIB2 参数表", "https://www.dwd.de/DE/leistungen/bufr_erweiterungen_national/grib2_parameter_tab.pdf?view=nasPublication"),
    "dwd_assimilation": ("DWD ICON-D2 业务系统与 KENDA 资料同化说明", "https://www.dwd.de/DE/fachnutzer/forschung_lehre/numerische_wettervorhersage/nwv_aenderungen/_functions/DownloadBox_modellaenderungen/icon_d2/pdf_2021/pdf_icon_system_10_02_2021.pdf?__blob=publicationFile&v=3"),
    "ch_assimilation": ("MeteoSwiss: Ensemble-Datenassimilation", "https://www.meteoschweiz.admin.ch/wetter/warn-und-prognosesysteme/icon-prognosesysteme/ensemble-datenassimilation.html"),
    "ifs_dynamics": ("ECMWF CY50R1, Part 3: Dynamics and Numerical Procedures", "https://www.ecmwf.int/en/elibrary/81733-ifs-documentation-cy50r1-part-3-dynamics-and-numerical-procedures"),
    "ifs_physics": ("ECMWF CY50R1, Part 4: Physical Processes", "https://www.ecmwf.int/en/elibrary/81734-ifs-documentation-cy50r1-part-4-physical-processes"),
    "ifs_assimilation": ("ECMWF CY50R1, Part 2: Data Assimilation", "https://www.ecmwf.int/en/elibrary/81732-ifs-documentation-cy50r1-part-2-data-assimilation"),
    "ifs_da_guide": ("ECMWF Forecast User Guide: 4D-Var", "https://confluence.ecmwf.int/spaces/FUG/pages/673550616/Section+2A.6+Model+Data+Assimilation+4D-Var"),
    "ifs_cycle": ("ECMWF: IFS Cycle 50r1 业务实施说明", "https://confluence.ecmwf.int/spaces/FCST/pages/567162191/Implementation+of+IFS+Cycle+50r1"),
    "ifs_st": ("ECMWF: operational spectral-transform dynamics and finite-volume option", "https://www.ecmwf.int/en/newsletter/158/meteorology/nonhydrostatic-finite-volume-option-ifs"),
    "overlap": ("ECMWF ecRad 培训: Cloud overlap parametrization", "https://events.ecmwf.int/event/331/contributions/3791/attachments/2397/4159/09.10_hogan_2023_ecrad_handson_expanded.pdf"),
    "api": ("Open-Meteo Forecast API 变量、单位与插值说明", "https://open-meteo.com/en/docs"),
    "dwd_api": ("Open-Meteo DWD ICON API", "https://open-meteo.com/en/docs/dwd-api"),
    "ch_api": ("Open-Meteo MeteoSwiss ICON API", "https://open-meteo.com/en/docs/meteoswiss-api"),
    "ifs_api": ("Open-Meteo ECMWF API", "https://open-meteo.com/en/docs/ecmwf-api"),
    "single_runs": ("Open-Meteo Single Runs API", "https://open-meteo.com/en/docs/single-runs-api"),
    "history_forecast": ("Open-Meteo Historical Forecast API", "https://open-meteo.com/en/docs/historical-forecast-api"),
    "history_weather": ("Open-Meteo Historical Weather API", "https://open-meteo.com/en/docs/historical-weather-api"),
    "noaa_clouds": ("NOAA: The Color of Clouds", "https://www.noaa.gov/jetstream/clouds/color-of-clouds"),
    "swiss_sunset": ("MeteoSwiss: Ciel rougeoyant - a l'aube et au crepuscule", "https://www.meteosuisse.admin.ch/meteo/meteo-et-climat-de-a-a-z/ciel-rougeoyant-a-l-aube-et-au-crepuscule.html"),
    "solar": ("NOAA: Solar Calculation Details", "https://gml.noaa.gov/grad/solcalc/calcdetails.html"),
    "usno_twilight": ("USNO: Rise, Set, and Twilight Definitions", "https://aa.usno.navy.mil/faq/RST_defs"),
    "wmo_colour": ("WMO International Cloud Atlas: Colour", "https://cloudatlas.wmo.int/en/appearance-of-clouds-colour.html"),
    "saito_2013": ("Saito et al. (2013): 摄影和辐射传输研究暮光气溶胶效应", "https://doi.org/10.2151/sola.2013-004"),
    "lee_2017": ("Lee and Mollner (2017): 晴空暮光高光谱观测与模拟", "https://doi.org/10.1364/AO.56.00G179"),
    "toledo_2026": ("Toledo (2026): 暮光颜色指数与高云高度", "https://doi.org/10.5194/amt-19-5905-2026"),
    "lin_2026": ("Lin et al. (2026): 三类暮光机器学习预测研究", "https://doi.org/10.1175/JAMC-D-25-0206.1"),
    "libradtran": ("Emde et al. (2016): libRadtran 辐射传输软件", "https://doi.org/10.5194/gmd-9-1647-2016"),
    "mystic": ("libRadtran 官方 MYSTIC 球面暮光示例", "https://www.libradtran.org/doku.php?id=basic_usage"),
    "ensemble_api": ("Open-Meteo individual-member Ensemble API", "https://open-meteo.com/en/docs/ensemble-api"),
}


def _section(section_id, title, text, sources=()):
    return {"id": section_id, "title": title, "text": text.strip(),
            "source_urls": [SOURCES[key][1] for key in sources]}


FORMULA_SECTIONS = [
    _section("two_layers", "先分清两层计算：天气预报与晚霞指数", r"""
第一层由 DWD、MeteoSwiss、ECMWF 等机构运行数值天气模式，预测云、水、风、温度等大气变量；本程序没有重新运行这些全球或区域模式。
第二层是本程序的晚霞后处理：从 Open-Meteo 取得某个明确模式的分层云量、降水、能见度等输入，在太阳落山方向取样，再用同一套经验公式计算 0-100 的观赏条件指数。
因此 ICON-D2、ICON-EU、ICON-CH2、ECMWF IFS 之间首先是天气输入不同；不是各机构分别提供了不同的官方晚霞评分公式。DIY 调整的是第二层的五项敏感度，不会更改任何机构的数值模式、云预报或资料同化。
下文给出本地后处理实际使用的完整公式及常数；机构的动力/物理方程仅作结构说明，完整数值算法和不同业务配置应查官方手册，不能简化为一条可直接替代机构模式的公式。
"""),
    _section("nwp", "天气模式到底在算什么", r"""
以下是解释物理含义的连续方程示意，不是本 Python 程序求解的方程，也不是完整业务模式的逐项代码。

物质导数: D()/Dt = partial()/partial_t + v dot grad()
质量: partial(rho)/partial_t + div(rho*v) = 0
动量示意: Dv/Dt + 2*Omega cross v = -grad(p)/rho + g_vector + F_physics
热力示意: D(theta)/Dt = Q_theta
水物质: partial(rho*q_i)/partial_t + div(rho*q_i*v) = rho*S_i - div(J_i)
状态关系示意: p = rho*R_d*T_v

rho 为密度，v 为三维风，p 为气压，theta 为位温，q_i 为水汽/云水/云冰/降水粒子的质量分数；S_i 表示凝结、蒸发、冻结等源汇，J_i 可表示沉降等通量。湿空气的精确状态变量、度量项与离散格式依模式定义而异。

ICON 的动力核心使用球面上的可压缩非静力欧拉形式，配合二十面体三角网格以及有限体积/差分算子，显式预报三维运动。实际天气模拟还耦合辐射、湍流、云微物理、对流、地表等参数化；不同区域系统可选不同设置。官方说明将动力离散描述为质量守恒，但不能据此声称其所有离散量都严格能量守恒。

业务 IFS 的传统谱变换动力框架采用静力原始方程和半隐式半拉格朗日积分。静力关系为 dp/dz = -rho*g；垂直运动与连续方程相联系。它也包含云、对流、辐射、湍流和地表物理。存在非静力研究/扩展选项，不应把所有 IFS 实验配置视为当前下载的同一个产品。

初始状态也不同。DWD ICON-D2 与 MeteoSwiss 的区域系统使用 KENDA/LETKF 一类集合资料同化框架；ECMWF IFS 使用 4D-Var 等资料同化方法。4D-Var 的简化代价函数可写为:
J(x0) = 0.5*(x0-xb)^T*B^(-1)*(x0-xb)
        + 0.5*sum_i[(H_i(M_i(x0))-y_i)^T*R_i^(-1)*(H_i(M_i(x0))-y_i)]
这里 xb 是背景预报、y_i 是观测、B/R_i 是误差协方差；M/H 表示模式演变与观测算子。真实业务还有弱约束、偏差处理及其他项，此式只解释为何同一观测日也可能产生不同初始云场。
""", ("icon", "icon_tutorial", "ifs_dynamics", "ifs_physics", "ifs_assimilation", "ifs_st", "ifs_da_guide", "dwd_assimilation", "ch_assimilation")),
    _section("model_differences", "模型差异、版本与预报时间", r"""
本程序明确选择模型，不用名称相同就假定输入相同：
ICON-D2: DWD，中欧，名义网格约 2 km，时效约 2 天。
ICON-EU: DWD，欧洲，约 7 km，约 5 天；较远时段可由 3 小时资料插值。
MeteoSwiss ICON-CH2: 瑞士及周边中欧，约 2 km，约 120 小时。
ECMWF IFS HRES 9 km (API id: ecmwf_ifs): 全球，最长约 15 天；本应用一周趋势使用其中 7 天。
核查日期: 2026-10-22。网格、模型版本、分发格式和变量可用性会变动；名义分辨率不等于云边缘定位精度，也不自动决定晚霞预报谁更准。

造成差异的可能环节包括网格/地形、物理参数化、初始同化、边界条件、初始化时刻、有效时刻、模式周期与 API 的空间/时间处理。仅凭一组评分无法证明其中哪一项导致当天差异；应核对保存的云量和资料来源。

初始化时刻是该次模式运行的参考时间；有效时刻是要预测的天气时刻；发布时间/获取时间又不同。API 每小时输出不一定意味着原始模式每小时输出。ECMWF 9 km 在当前接口说明中，前 90 小时为 1 小时步长，90 小时后为 3 小时，144 小时后为 6 小时，再由 API 整理成逐小时序列。本程序进一步做 10 分钟插值，不能制造新的 10 分钟预报信息。

ECMWF 业务在 2026-05-12 从 06 UTC run 起升级至 IFS Cycle 50r1；旧 HRES 与 ENS Control 已合并为同一控制预报。Open-Meteo 仍使用 IFS HRES 9 km 的产品名称。因此界面名称是接口产品标识，不是对具体历史业务配置的完整描述。对旧日期应保留具体 run 和来源，不能只看今天的模型介绍。
""", ("dwd_api", "ch_api", "ifs_api", "ifs_cycle")),
    _section("clouds", "低云、中云、高云是什么意思；为何不能相加", r"""
cloud_cover_low / mid / high 分别是低、中、高层云覆盖率，单位 %。它们描述不同垂直层的覆盖范围，不是把同一幅天空切成互不相交的三块。云层可以上下重叠，所以低云 60%、中云 50%、高云 40% 并不表示总云量 150%，也不该把三者归一化到总和 100%。

Open-Meteo 通用变量说明用低云约至 3 km、中云约 3-8 km、高云约 8 km 以上帮助理解。但原生模式可能按气压层或自己的诊断方法分层。DWD 原生参数表例如将 CLCM 标为 400-800 hPa 的中云。气压层并不是固定的海拔高度。不能据 API 名字推断每团云的精确云底/云顶，也不能把所有模式的分层边界视为完全相同。

总云量 cloud_cover 是模式/API 单独给出的诊断量，受层间重叠处理影响，并不一定等于低中高三层的简单加和。本程序要求总云量可用并把它保存在结果中，但当前五项指数公式实际使用分层云量，没有用总云量替换三层，也没有用它作为第六项权重。

后文 q = 1-(1-m)*(1-h) 是本程序人为选择的中高云合并代理；它不是观测到的实际重叠率，也不是从官方总云量精确反演出的云覆盖。
""", ("api", "dwd_parameters", "overlap")),
    _section("inputs", "变量、单位和记号", r"""
记号 clip(x)=min(1,max(0,x)); mean 为算术平均；median 为中位数；exp 为自然指数；ln 为自然对数；^ 表示幂。
每个空间点: l=cloud_cover_low/100, m=cloud_cover_mid/100, h=cloud_cover_high/100，均为 0-1。
观察点: L0 为低云百分数(0-100)，l0=L0/100；H 为 2 米相对湿度百分数；V 为能见度(米)；P 为 API 的 preceding-hour precipitation sum (mm)。P 是前一小时累计降水量，不是瞬时雨强；在日落附近线性插值后也不能当成严格的分钟降水量。
C、K、B、R、T 五个系数均为 0-1 附近的无量纲乘数；越接近 1 表示该项施加的衰减越小。它们不是各项得分、百分比或事件概率。
必需输入: 总云量、低中高云、降水。可选输入: 相对湿度、能见度。缺失值保留为缺失，不补成晴天。
""", ("api", "ifs_api")),
    _section("sampling", "太阳几何、空间采样与时间插值", r"""
默认地点巴塞尔: 纬度 47.5596，经度 7.5886；本地时间 Europe/Zurich，计算/请求采用 UTC 后再转回本地时区。
太阳位置计算采用 NOAA/Meeus 风格的儒略世纪太阳历算近似。日落定义为太阳中心的几何高度下降穿过 horizon_deg-0.833 度；horizon_deg 默认为 0。0.833 度近似涵盖标准折射与太阳视半径，真实折射和地形会改变可见日落。本程序不读取真实山脊/建筑物轮廓。
从当地正午开始每小时搜索下降交点，最多检查后续 18 小时，交点区间二分 30 次；高精度数值搜索不表示大气/地形的真实日落也有同等精度。

取日落太阳方位 A（正北=0，顺时针）。可着色云层区包含观察点以及距其 25 km 的 A、A+180、A-90、A+90 四个点，共 5 点。
夕阳入射通道取 A-15、A、A+15 三条方位；各取距观察点 40、100、180 km，共 9 点。合计 14 个采样点。球面大圆目的地公式采用地球半径 6371.0088 km；请求坐标四舍五入到小数点后 5 位。实际返回网格点可能偏离请求坐标，结果保存返回经纬度供核对。
这些距离、角度和平均方法是本程序的工程选择，不是光子的真实轨迹，不是云层高度与地球阴影的完整三维追踪。

窗口在日落 -30,-20,-10,0,+10,+20,+30 分钟，共 7 时刻。输入只在相邻且可用的逐小时资料间线性插值:
x(t)=(1-f)*x(t0)+f*x(t1), f=(t-t0)/(t1-t0)
禁止超出资料范围外推；相邻时刻间隔超过 3700 秒时拒绝插值。云量/湿度须在 0-100，降水/能见度须非负；两端缺失或不合法则该变量缺失。10 分钟的密集展示不增加原始资料的分辨率。
""", ("solar", "api")),
    _section("canvas", "公式 1：可着色云层 C", r"""
对可着色区域中的每个有效空间点 j:
q_j = 1-(1-m_j)*(1-h_j)
b_j = min(1,q_j/0.35) * [1-0.18*max(0,(q_j-0.80)/0.20)]
c_j = max(b_j, 0.72*l_j*(1-l_j))
C = mean(c_j)

为何有这一项：彩霞需要有云层被红橙色阳光照到；完全少云仍可能有漂亮晴空渐变，但不是这套云彩着色指数的重点。
0.35 使合并中高云代理达到约 35% 时第一部分饱和；0.80/0.20 定义很高覆盖时的线性折减区；0.18 将这部分折减的最大幅度设为 18%。这是覆盖代理，不知道云到底厚不厚。
0.72*l*(1-l) 保留部分低云也可着色的可能；它在 l=0.5 时最高为 0.18，避免把低云满天直接当成理想着色云层。
本项所有数值均由本程序人为设定，没有通过巴塞尔独立晚霞资料拟合，也不是 NOAA/MeteoSwiss 的校准系数。高覆盖就折减只能视为弱代理，可能误判薄而大范围的高云。
""", ("noaa_clouds",)),
    _section("corridor", "公式 2：夕阳入射通道 K", r"""
每个入射通道采样点 j:
k_j = max(0.08, 1-0.78*l_j^1.5-0.15*m_j^1.5)
每条方位 r: K_r = exp(mean(ln(k_j)))
三个方位合并: K = mean(K_r)

为何有这一项：本地有云不代表云能够被照亮；日落方向远处较厚的云可能挡住照射云底的阳光。
0.78 为低云较强衰减，0.15 为中云较弱衰减；1.5 决定云量增加时衰减曲线；0.08 是防止对数出现零值及避免全通道被一刀切为零的工程下限。
一条方向使用几何平均，让较受阻的采样点影响整条通道；再平均三个方位，允许方向附近有不同云缝。这些不是实际透射率、独立晴空概率或辐射传输积分。
当前公式没有直接用高云减少 k_j，这是缺乏高云光学厚度资料时的简化；很厚的高云同样可能遮光，因此仍可能高估照明条件。
""", ("swiss_sunset",)),
    _section("view_rain", "公式 3-4：本地遮挡 B 与降水 R", r"""
B = 1-0.88*l0^1.7
R = exp(-0.70*P)

为何有 B：即使远处有被照亮的中高云，观察点上方较多低云也可能挡住观看。0.88 是强度，1.7 是曲线形状；l0=1 时 B=0.12，l0=0 时 B=1。
为何有 R：窗口附近降水常与局地遮挡和不佳可见性并存，程序给予连续折减；0.70 控制折减速度，不是“下雨就绝不出现晚霞”。默认时 P=1 mm 对应乘数 exp(-0.70)，不意味着 70% 的晚霞概率被减掉。
雨后并不会自动加分；程序没有“雨后一定火烧云”的规则。本项参数没有独立校准，也没有模拟所有降水微物理。
"""),
    _section("transparency", "公式 5：透明度 T 及缺失回退", r"""
优先使用可用能见度 V（米）:
T = 0.20+0.80*clip((V-1000)/19000)^0.35
V<=1000 m 时 T=0.20，V>=20000 m 时 T=1；中间由 0.35 的幂决定平滑曲线。

如果能见度缺失但相对湿度 H 可用:
T = 0.92-0.25*clip((H-90)/10)*clip((L0-50)/50)
H<=90% 或低云<=50% 时取 0.92；高湿和高低云同时出现时进一步折减，极限为 0.67。湿度与低云只作代理，不能替代实际能见度，更不能代表气溶胶的垂直分布。

如果能见度与湿度都缺失:
T = 0.90，并标记 unknown_neutral_discount。

1000、19000、0.20、0.80、0.35、0.92、0.25、90、10、50、0.90 都是本程序为平滑和缺失资料处理设定的数值；它们不是已验证的大气光学定律。缺失能见度会有明确提示，不会假定为“无限好”。
"""),
    _section("score_weights", "总公式、默认权重与 DIY 的准确含义", r"""
默认逐时观赏条件指数:
S(t) = 100*C^0.70*K^0.80*B^1.00*R^1.00*T^1.00
计算后限制在 0-100，逐时保存到小数点后 3 位。

乘法的含义是需要多项条件配合；一项较弱会压低总体。它不是“五项各拿若干分再相加”，每个系数也不是概率。

DIY 对应五项顺序: canvas, corridor, view, rain, transparency。
先把输入正权重归一化成 p_i，总和为 100；每项归一化占比允许在 5%-50%。每项指数为:
a_i = 4.5*p_i/100
S_DIY(t) = 100*C^a_c*K^a_k*B^a_b*R^a_r*T^a_t
其中 a_c+a_k+a_b+a_r+a_t=4.5，默认指数精确为 (0.70,0.80,1.00,1.00,1.00)。默认显示占比约为 (15.56,17.78,22.22,22.22,22.22)%，显示舍入不应用来改变默认的精确指数。

占比是对数公式中的敏感度分配。对单项 0<f<1，其他指数保持不变时，指数越大，f^a 越小，因此该项不足会施加更强的衰减。实际归一化总和固定，上调一项会降低其他项占比，所以最终指数可能升也可能降，取决于各系数的相对强弱。
严格地说，当各项都大于 0 且未受到后续上限限制时:
ln(S/100)=a_c*ln(C)+a_k*ln(K)+a_b*ln(B)+a_r*ln(R)+a_t*ln(T)
partial ln(S/100)/partial ln(f_i)=a_i（其他指数保持不变）
因 R=exp(-0.70*P)，DIY 后降水的有效指数项为 exp(-0.70*a_r*P)。因此调整 rain 占比确实改变降水衰减敏感度，不只是改一个文字标签。

5%-50% 的限制保持五项都参与；全零、缺项和非法数字不能作为有效配置。DIY 不会更改五项内部的工程常数、空间采样、缺失处理或资料覆盖上限。命名保存、恢复默认和应用配置用于比较不同实验方案，不代表新配置已经得到气象验证。
"""),
    _section("aggregation", "空间、时间、模型汇总与质量门槛", r"""
每个时刻必须有完整观察点必需变量；至少 3/5 个可着色区域点、6/9 个入射通道点，且每条方位至少 2 个有效点。不满足则该时刻无可用指数。
7 个时刻中至少 5 个有效，才计算当天该模型结果。逐时指数先保存到 3 位小数，再取中位数；若缺少任何一个窗口时刻，或任一有效时刻未达到 5 个云层区点/9 个通道点，标为 partial，当天模型指数上限为 60。最终日指数四舍五入到 1 位。
peak_score 和 peak_time 只描述该输入窗口内最高的插值结果，不是可靠的分钟级拍照时间预报，也不替代日中位值。
界面分项通常展示每个系数的时间中位值；分别取中位数后再相乘不一定还原逐时总指数的中位数。

近两天的综合值取成功模型日指数的中位数，保留最小值、最大值和成功数量；没有可用模型时为资料不足，失败模型不补零。若只有 1 个模型，不存在跨模型分歧可评估；最大值减最小值>=20 时提示分歧较大。范围只是模型范围，不是置信区间。
原三模型都属于 ICON 体系，不能当成三次独立验证；一周趋势另以明确的 ECMWF IFS 输入计算，应看清界面显示的是哪套结果，不能把一种模型的一周趋势冒充三模型共识。

解释等级: S>=65 值得重点关注；45<=S<65 有机会，临近日落复查；25<=S<45 条件有限；S<25 条件较弱；无 S 为资料不足。开发案例的捕捉阈值默认 45。这些边界为应用提示，未经总体概率校准。
"""),
    _section("verification", "事前预测、历史回测与尚未验证的部分", r"""
forecast 为当前取得的天气预报。日落前 30 分钟以前取得可记为事前结果；落在日落前后 30 分钟窗口中属临近判断；窗口结束后再查的最新模式结果只能回顾，不能冒充此前预测。
single-run 用固定 UTC 初始化时刻的历史整次预报。程序假设 run 后 6 小时才可用，并要求它早于模拟决策时刻，且决策时刻早于日落。这是保守可用性假设，不是逐次发布日志核验。默认 00 UTC run、当天偏移 0、当地 12 点决策；也可用前一天 run。
Historical Forecast API 把每次 run 最前几个小时拼成连续时间序列，不能直接当成固定提前量回测；Historical Weather/reconstruction 是分析或再分析重建，不是当时已经发布的预测，更不是晚霞照片真值。

少量、挑选出的正例不能估计总体准确率、误报率或概率校准，也不能证明新程序优于其他方法。任何重新选择 DIY 权重的做法，都需要额外、独立且包含正负例的日期检验。
所有五项常数、距离、阈值和默认/DIY 敏感度属于本程序的工程设计。官方资料支持为何考察阳光、云和遮挡，不支持这些数值已经校准。
缺少云光学厚度、三维云结构、卫星临近更新、气溶胶垂直资料和真实地形遮光，可能漏掉或高估晚霞。低指数也不排除清空渐变、局地短暂云缝或模型未预报到的云层。
""", ("single_runs", "history_forecast", "history_weather")),
    _section("solar_appendix", "附录：太阳位置与球面坐标的数值常数", r"""
此附录记录本地历算实现，三角函数内部采用弧度；下列角度系数以度为单位，再转弧度。它们不是晚霞评分权重。
JD = unix_seconds/86400 + 2440587.5
t = (JD-2451545.0)/36525
L0 = [280.46646+t*(36000.76983+0.0003032*t)] mod 360
M = 357.52911+t*(35999.05029-0.0001537*t)
e = 0.016708634-t*(0.000042037+0.0000001267*t)
C_sun = [1.914602-t*(0.004817+0.000014*t)]*sin(M)
        +(0.019993-0.000101*t)*sin(2*M)+0.000289*sin(3*M)
omega = 125.04-1934.136*t
lambda = L0+C_sun-0.00569-0.00478*sin(omega)
epsilon = 23+[26+(21.448-t*(46.815+t*(0.00059-0.001813*t)))/60]/60
          +0.00256*cos(omega)
decl = asin(sin(epsilon)*sin(lambda))
y = tan(epsilon/2)^2
E = 4*degrees[y*sin(2*L0)-2*e*sin(M)+4*e*y*sin(M)*cos(2*L0)
              -0.5*y^2*sin(4*L0)-1.25*e^2*sin(2*M)]
minutes = UTC_hour*60+UTC_minute+UTC_second/60+microsecond/60000000
HA = [((minutes+E+4*longitude) mod 1440)/4]-180
elevation = degrees(asin(clip(sin(lat)*sin(decl)+cos(lat)*cos(decl)*cos(HA),-1,1)))
azimuth = [degrees(atan2(sin(HA),cos(HA)*sin(lat)-tan(decl)*cos(lat)))+180] mod 360

注意本附录此处的 clip(x,-1,1) 表示限制在 [-1,1]，不同于前文默认 clip(x) 的 [0,1]。
目的地计算: delta=distance_km/6371.0088，给定出发纬度 phi、经度 lam、方位 b:
phi2 = asin(sin(phi)*cos(delta)+cos(phi)*sin(delta)*cos(b))
lam2 = lam+atan2(sin(b)*sin(delta)*cos(phi),cos(delta)-sin(phi)*sin(phi2))
经度规范到 [-180,180)，请求坐标取 5 位小数；方位记录为 3 位。公式代码以同包 basel_sunset.py 中 solar_position、sunset_time、destination 为最终复现依据。
NOAA 页面说明它的太阳计算器目前不再主动维护；此程序使用相关历算结构，并没有调用其网站来取得逐日太阳位置。标准折射近似与未知地形仍限制实际可见日落精度。
""", ("solar",)),
    _section("v24_timing", "v2.4 新增：条件照明时段与地影几何", r"""
新增诊断用于解释什么时候仍可能有直射阳光照到某个高度的云，默认五因子指数及 DIY 的数学形式仍按前文计算。几何可受照不等于实际出现晚霞，也不是新的已验证观赏概率。
时间诊断默认另取日落前后各 60 分钟、每 5 分钟一个时刻，共 25 点；天气指数仍由原始小时资料插值。原来的 7 点窗口及其中位数不被这个新增图替换。几何情景高度为 1、2、5、10、13 km，分别在 5 个云层采样点计算，并保留观察点边界与周边点的边界范围。
设球形地球 R=6371.0088 km，云点的假设海拔 h（km）与该云点位置的太阳中心几何高度 e：
theta_h = degrees(acos(R/(R+h)))
太阳中心直射光在只考虑地球实体时可到达云点，当 e >= -theta_h。
对于 e<0: h_shadow = R*(1/cos(e)-1)；对于 e>=0: h_shadow=0。
三角函数内部使用弧度。不同经纬度的云点使用它自己的太阳高度，不用巴塞尔高度替代整个区域。

这些公式来自球面射线相交。它们不包含真实云层光学厚度、远处云遮挡、气溶胶、山脊、建筑、折射与太阳圆盘。标准可见日落的 -0.833 度已经包含太阳视半径和平均地平折射，不能再次把它加到地影公式中。无折射几何边界也不是实际最迟受照的严格上界。

当前天气资料主要给分层云量，没有每团云的真实高度。假设低/中/高云高度情景只能用于敏感性分析；即使某个接口有 cloud_base，最低云底也不等于所有中高云的高度。几何时间线的细采样不改变天气仍为小时/多小时输入这一限制。

窗口内的最高插值指数可能受范围截断或天气缓慢变化支配，不应当作现场彩霞峰值。本程序将“最高天气指数”和“假设云高的照明参考时段”分开说明；时段和颜色仍需实测记录验证。
""", ("usno_twilight", "toledo_2026", "ch_api", "ifs_api")),
    _section("v24_colours", "v2.4 新增：候选色系而非精确颜色预报", r"""
太阳高度 +6、0、-2、-4、-6、-12 度用于组织界面的观赏参考区间。0 度是几何地平，-6/-12 度对应官方暮光定义；+6/-2/-4 等其余分段为本程序的展示选择。即使使用官方暮光边界，也不能把它们称为橙色转粉色、粉色转蓝色的普遍定律。
另外保留 +3 度和标准日落 -0.833 度的交点供参考；+3 至 -6 度的宽参考窗口也是应用展示选择，不是已验证的实际晚霞起止或强度边界。
候选解释可以说“仍可能有暖色直射光”“部分较高云层仍可能着色”“晴空色带与散射暮光仍可能存在”；不同云层与观测方向可以同时有不同颜色。界面颜色仅是示意，不是计算得到的真实 RGB。
要预测光谱和实际色度，还需云光学厚度及粒子性质、气溶胶垂直分布、臭氧、观测方向和多次散射处理。libRadtran/MYSTIC 可以作为将来条件模拟工具，本版本没有运行其求解器，也没有把其软件验证当成巴塞尔观赏预测验证。
""", ("wmo_colour", "saito_2013", "lee_2017", "libradtran", "mystic")),
    _section("v24_ensemble", "v2.4 新增：CH1 与真实集合成员", r"""
ICON-CH1 可作更近时段的输入比较：当前接口名义网格约 1 km、原生云量约逐小时、时效约 33 小时。它并不是完整一周的模型；请求 15 分钟资料也不意味着获得原生 15 分钟分层云量。更细网格仍可能给错云区位置或时间。
CH1 为额外可选比较，原三模型默认选择保留。集合页另行选择 CH1、CH2、IFS 0.25 度或 AIFS 0.25 度等已核查接口；预报时效与成员数依模型而异，默认 CH2 的时效约 120 小时。

真实集合与“不同模型各算一次”不同：CH1/CH2 集合分别提供多个扰动成员。程序必须按实际返回的可用成员逐一应用同一套完整空间、时间和缺失规则，才能汇总成员的观赏条件指数；不能把均值云量代入非线性公式后冒充成员评分分布。
成员 P10/P50/P90 是指数分布的分位值，不是出现晚霞的 10%/50%/90% 概率，也不是已校准的观测置信区间。成员数量和缺失情况必须一同显示；只有集合平均值或只有一个成员不能伪装成完整集合分布。
分位值采用线性插值：把有效成员日指数（各保存 1 位小数）排序为 s[0..n-1]；对 p=0.10/0.50/0.90，令 x=(n-1)*p，j=floor(x)，f=x-j，则 Q(p)=(1-f)*s[j]+f*s[min(j+1,n-1)]，显示到 1 位小数。
集合至少需要 5 个有效成员，且有效数量达到预期成员数的 70%，才显示分位值。以本次接口核查的 CH1 11 个、CH2 21 个、IFS/AIFS 51 个为例，对应至少 8、15、36 个有效成员。未达到门槛时仍可保留实际有效成员结果，但分位值为缺失。5 和 70% 为本程序缺失资料门槛，不能解读为观测可信度。
每个成员沿用原来的 14 点空间/7 时刻规则、至少 5 个有效时刻和 partial 上限 60；不会因为选择集合而放松数据质量。集合页当前计算当前/未来日期，不把最新集合误记为旧日期的事前预报，也不自动把诊断写成旧历史记录。
集合成员档案在当前公共接口只有约 3 天历史，更早的日期不能由这个接口直接复原完整的当时集合进行验证。接口有变量名称也不保证具体模型和日期确有该字段；空值不能补成晴天。
""", ("ch_api", "ensemble_api")),
    _section("v24_literature", "v2.4 文献依据和后续实证路线", r"""
已发表的暮光预测研究给出了可参考的标签设计：Lin 等(2026)的出版方摘要描述深圳视频、ECMWF/CAMS 输入及无色、火烧云、少云晴空橙/粉色三类。我们本次未取得可直接复用的训练权重，未核实其完整训练/测试提前量细节，不能宣称已经复现其 RF+LightGBM 或继承其性能。
Toledo(2026)研究颜色指数与薄高云高度，主要核对的是辐射传输模型，不能据此把普通厚云的最美分钟称为经过现场验证。摄影/高光谱研究支持颜色机制的重要性，但不是我们五项工程系数的校准数据。

用户描述的案例需要核对照片拍摄时刻与连续颜色变化，不能单独为新配置提供独立性能证明。
后续应记录西/东视角连续影像、原始拍摄时间和固定曝光/白平衡，并纳入普通日及阴性日；标注彩色云、晴空色带、起止和峰值宽窗口。按日期先后分开训练、调参和最终测试，使用当时已经发布的天气资料，分别考察类别表现、误报、时间窗口重叠与时间误差，才有条件训练本地模型并检验泛化。
""", ("lin_2026", "toledo_2026")),
]


def reference_sections():
    """Return independent section dictionaries suitable for a Tk notebook/list."""
    return deepcopy(FORMULA_SECTIONS)


def reference_text():
    """Complete plain text, with ASCII mathematics and primary-source URLs."""
    blocks = [f"巴塞尔晚霞程序 v{REFERENCE_VERSION}：完整公式说明\n核查日期：{REVIEWED_DATE}"]
    for number, section in enumerate(FORMULA_SECTIONS, 1):
        block = f"{number}. {section['title']}\n\n{section['text']}"
        if section["source_urls"]:
            block += "\n\n本节官方来源：\n" + "\n".join(section["source_urls"])
        blocks.append(block)
    return "\n\n".join(blocks) + "\n"


def reference_markdown():
    """Same authoritative content for the accompanying standalone document."""
    blocks = [f"# 巴塞尔晚霞程序 v{REFERENCE_VERSION}：完整公式说明\n\n核查日期：{REVIEWED_DATE}"]
    for section in FORMULA_SECTIONS:
        block = f"## {section['title']}\n\n{section['text']}"
        if section["source_urls"]:
            block += "\n\n官方来源：\n\n" + "\n".join(f"- <{url}>" for url in section["source_urls"])
        blocks.append(block)
    return "\n\n".join(blocks) + "\n"


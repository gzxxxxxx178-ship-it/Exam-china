"""Low-frequency discovery of public recruitment notices and their job lists."""
import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, time as day_time, timedelta
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

import httpx
from openpyxl.utils.exceptions import InvalidFileException
from selectolax.parser import HTMLParser
from xlrd.biffh import XLRDError

from app.crawlers.base import DiscoveredItem, ParsedRecruitment, RawPayload, SourceAccessBlockedError
from app.crawlers.bulk_tables import parse_bulk_book
from app.crawlers.current_tables import parse_current_book, parse_enterprise_text, parse_shanghai_text
from app.crawlers.job_tables import identity, parse_book, parse_chengtong
from app.crawlers.notice_tables import parse_notice_tables
from app.domain.enums import RecruitmentStatus, RecruitmentType
from app.domain.status import effective_status


@dataclass(frozen=True)
class Feed:
    index: str
    pattern: str
    organization: str
    category: RecruitmentType
    region: str = ""
    attachment_host: str | None = None
    single_notice: bool = False
    bulk: bool = False
    seed: str | None = None
    current: bool = False


RECRUITMENT = (
    r"(?!.*(?:拟聘|拟录|延长|延期|结果|笔试|面试|体检|递补|名单|调整|公示|更正|"
    r"取消|核减|变更|补充公告|资格复审|成绩|终止))"
)
INSTITUTION_NOTICE = RECRUITMENT + r".+(?:学院|大学|学校|博物馆|中心|医院).*招聘.*公告.*"
ENTERPRISE_NOTICE = RECRUITMENT + r".*(?:公司|集团|企业).*招聘.*公告.*"


FEEDS = {
    "minhou_teachers": Feed(
        "https://www.minhou.gov.cn/xjwz/zwgk/zdlyxxgk/jydt/jszl/", RECRUITMENT + r"闽侯县教育局关于20\d{2}年.*招聘公告",
        "闽侯县教育局", RecruitmentType.PUBLIC_INSTITUTION, "福建省福州市闽侯县", current=True,
    ),
    "sheyang_teachers": Feed(
        "https://www.sheyang.gov.cn/col/col24040/index.html", RECRUITMENT + r".*射阳县教育局下属事业单位.*公开招聘教师公告",
        "射阳县政府", RecruitmentType.PUBLIC_INSTITUTION, "江苏省盐城市射阳县", current=True,
    ),
    "yancheng_doctors": Feed(
        "https://jsychrss.yancheng.gov.cn/col/col3431/index.html", RECRUITMENT + r"江苏省盐城市20\d{2}年公开招聘博士研究生公告",
        "盐城市人社局", RecruitmentType.PUBLIC_INSTITUTION, "江苏省盐城市", current=True,
    ),
    "yancheng_companies": Feed(
        "https://jsycgzw.yancheng.gov.cn/col/col522/index.html", RECRUITMENT + r"江苏省盐城市20\d{2}年公开招聘博士研究生公告",
        "盐城市国资委", RecruitmentType.SOE_LOCAL, "江苏省盐城市", current=True,
    ),
    "yancheng_health": Feed(
        "https://wsj.yancheng.gov.cn/col/col2440/index.html", RECRUITMENT + r".*盐城市卫生健康委.*直属事业单位.*公开招聘(?:优秀青年人才|专业技术人员|工作人员)公告",
        "盐城市卫生健康委员会", RecruitmentType.PUBLIC_INSTITUTION, "江苏省盐城市", current=True,
    ),
    "changshu_education": Feed(
        "https://www.changshu.gov.cn/zgcs/c100456/list.shtml", RECRUITMENT + r"常熟市教育局下属事业单位.*公开招聘.*公告",
        "常熟市政府", RecruitmentType.PUBLIC_INSTITUTION, "江苏省苏州市常熟市", current=True,
    ),
    "zhanjiang_hiring": Feed(
        "https://www.zhanjiang.gov.cn/zwgk/rsxx/gkzl/", RECRUITMENT + r".*湛江市(?:卫生健康局|教育局).*事业单位.*公开招聘.*公告",
        "湛江市政府", RecruitmentType.PUBLIC_INSTITUTION, "广东省湛江市", current=True,
    ),
    "huiyang_urban": Feed(
        "https://www.hzhyct.com/joinudic", RECRUITMENT + r".*惠阳区城市建设投资集团.*招聘.*",
        "惠阳城投集团", RecruitmentType.SOE_LOCAL, "广东省惠州市惠阳区",
        attachment_host="huizhouchengtous.oss-cn-shenzhen.aliyuncs.com", current=True,
    ),
    "sichuan_soe": Feed(
        "https://gzw.sc.gov.cn/scsgzw/CU230408/cu_list.shtml",
        RECRUITMENT + r"四川港投.*公司.*招聘公告.*",
        "四川省国资委", RecruitmentType.SOE_LOCAL, "四川省", current=True,
    ),
    "cscec_second": Feed(
        "https://2bur.cscec.com/zyfz6/zpxx6/", RECRUITMENT + r".+招聘启事",
        "中国建筑第二工程局有限公司", RecruitmentType.SOE_CENTRAL, current=True,
    ),
    "liwan_teachers": Feed(
        "https://www.lw.gov.cn/ywdt/lwzp/",
        RECRUITMENT + r".*教育局.*公开招聘.*事业编制教师公告.*",
        "广州市荔湾区政府", RecruitmentType.PUBLIC_INSTITUTION, "广东省广州市荔湾区", current=True,
    ),
    "dongguan_teachers": Feed(
        "https://edu.dg.gov.cn/jyzx/gsgg/",
        RECRUITMENT + r".*教育局.*公开招聘.*事业编制教师公告.*",
        "东莞市教育局", RecruitmentType.PUBLIC_INSTITUTION, "广东省东莞市", current=True,
    ),
    "qingdao_hiring": Feed(
        "https://hrss.qingdao.gov.cn/ztzl_47/sydwzp_47/zpjz_47/",
        RECRUITMENT + r".*(?:公开招聘事业单位工作人员|(?:事业单位|学院|学校|医院|大学).*招聘).*公告.*",
        "青岛市人社局", RecruitmentType.PUBLIC_INSTITUTION, "山东省青岛市", current=True,
    ),
    "jiangsu_hiring": Feed(
        "https://jshrss.jiangsu.gov.cn/col/col78506/index.html", INSTITUTION_NOTICE,
        "江苏省人社厅", RecruitmentType.PUBLIC_INSTITUTION, "江苏省", current=True,
    ),
    "shanghai_hiring": Feed(
        "https://rsj.sh.gov.cn/tzpgg_17408/", INSTITUTION_NOTICE,
        "上海市人社局", RecruitmentType.PUBLIC_INSTITUTION, "上海市", current=True,
    ),
    "chongqing_soe": Feed(
        "https://gzw.cq.gov.cn/gqzp/index.html", ENTERPRISE_NOTICE,
        "重庆市国资委", RecruitmentType.SOE_LOCAL, "重庆市", current=True,
    ),
    "gulou_soe": Feed(
        "https://www.gl.gov.cn/xjwz/zwgkml/zdlyxxgk/gyqy/gyqyzp/", ENTERPRISE_NOTICE,
        "福州市鼓楼区政府", RecruitmentType.SOE_LOCAL, "福建省福州市鼓楼区", current=True,
    ),
    "shantou_soe": Feed(
        "https://www.shantou.gov.cn/gzw/zwgk/tzgg/", ENTERPRISE_NOTICE,
        "汕头市国资委", RecruitmentType.SOE_LOCAL, "广东省汕头市", current=True,
    ),
    "cscec_development": Feed(
        "https://cscdc.cscec.com/rlzy/shzpp/", ENTERPRISE_NOTICE,
        "中国建筑发展有限公司", RecruitmentType.SOE_CENTRAL, current=True,
    ),
    "fujian_talent": Feed(
        "https://rst.fujian.gov.cn/zw/ztzl/zxzt/sydwrczp/gccrczpfa/",
        RECRUITMENT + r"(?=.*20\d{2}年)(?=.*(?:大学|学院|医院|妇幼保健院|中心|研究所|研究院))"
        r"(?=.*(?:高层次|博士学位))(?=.*招聘).+方案(?:（[一二三四五]）)?",
        "福建省人社厅", RecruitmentType.PUBLIC_INSTITUTION, "福建省",
        seed="https://rst.fujian.gov.cn/zw/ztzl/zxzt/sydwrczp/gccrczpfa/202603/t20260309_7107667.htm",
    ),
    "zibo_health_2026": Feed(
        "https://ws.zibo.gov.cn/art/2026/11/30/art_814_3033426.html",
        r"2026年淄博市市属卫生健康系统事业单位高层次人才招聘（第二批）公告",
        "淄博市卫健委", RecruitmentType.PUBLIC_INSTITUTION, "山东省淄博市",
        single_notice=True, bulk=True,
    ),
    "sheyang_health_2027": Feed(
        "https://www.sheyang.gov.cn/col/col24040/index.html",
        r"江苏省射阳县卫生健康委员会直属事业单位20\d{2}年(?:第[一二三四五六七八九十\d]+批)?公开招聘工作人员公告",
        "射阳县政府", RecruitmentType.PUBLIC_INSTITUTION, "江苏省盐城市射阳县",
        seed="https://www.sheyang.gov.cn/art/2026/12/16/art_24040_4476111.html", bulk=True,
    ),
    "beijing_exam": Feed(
        "https://www.beijing.gov.cn/gongkai/rsxx/gwyzk/index.html",
        r"北京市各级机关20\d{2}年度考试录用公务员公告", "北京市公务员局",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "北京市",
    ),
    "hunan_exam": Feed(
        "https://www.hxw.gov.cn/", r"湖南省20\d{2}年考试录用公务员(?:专题)?",
        "湖南省公务员局", RecruitmentType.CIVIL_SERVICE_PROVINCE, "湖南省", "img.hxw.gov.cn",
    ),
    "henan_exam_2026": Feed(
        "https://www.nanyang.gov.cn/2026/01-06/1369249.html",
        r"河南省2026年度统一考试录用公务员公告", "河南省公务员局",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "河南省", "oss.nanyang.gov.cn", True,
    ),
    "hubei_exam_2026": Feed(
        "https://www.hbhr.gov.cn/hrqxxgk/xxgkml/gwyzk/202601/t20260113_745973.html",
        r"湖北省2026年度省市县乡考试录用公务员招考职位表", "湖北省人事考试网",
        RecruitmentType.CIVIL_SERVICE_PROVINCE, "湖北省", single_notice=True,
    ),
    "beijing_institution": Feed(
        "https://rsj.beijing.gov.cn/xxgk/gkzp/",
        r"(?!.*(?:拟聘|更正|补充公告|面试公告|成绩|延期|取消)).+公开招聘.*公告.*",
        "北京市人力资源和社会保障局", RecruitmentType.PUBLIC_INSTITUTION, "北京市",
    ),
    "shijiazhuang_soe": Feed(
        "https://gzw.sjz.gov.cn/", r"石家庄市市属国有企业.*公开招聘.*公告",
        "石家庄市国资委", RecruitmentType.SOE_LOCAL, "河北省石家庄市",
    ),
    "chengtong_hq": Feed(
        "https://www.cctgroup.com.cn/cctgroup/rlzy/rczp/index.html",
        r"中国诚通控股集团有限公司总部.*公开招聘公告", "中国诚通控股集团有限公司",
        RecruitmentType.SOE_CENTRAL,
    ),
    "guangdong_institution_2026": Feed(
        "https://www.zhanjiang.gov.cn/zjsfw/bmdh/rsj/zwgk/ztlm/gkzl/content/mpost_2143632.html",
        r"广东省事业单位2026年集中公开招聘高校毕业生公告",
        "湛江市人社局", RecruitmentType.PUBLIC_INSTITUTION, "广东省",
        single_notice=True, bulk=True,
    ),
    "jilin_soe": Feed(
        "https://gzw.jl.gov.cn/gqdt/qyzp/",
        r"吉林省国资委监管企业20\d{2}年度第[一二三四五六七八九十\d]+次集中招聘公告",
        "吉林省国资委", RecruitmentType.SOE_LOCAL, "吉林省",
        seed="https://gzw.jl.gov.cn/gqdt/qyzp/202607/t20260710_3648429.html", bulk=True,
    ),
    "tibet_central_2026": Feed(
        "https://rsj.shannan.gov.cn/xwzx/zpxx/",
        r"(?:20\d{2}年)?中央企业面向西藏籍高校毕业生专项招聘公告",
        "山南市人社局", RecruitmentType.SOE_CENTRAL, "",
        seed="https://rsj.shannan.gov.cn/xwzx/zpxx/202605/t20260522_169861.html", bulk=True,
    ),
    "hubei_institution_2026": Feed(
        "https://rst.hubei.gov.cn/bmdt/ztzl/ywzl/hbsszsydwgkzp/zpgg/202602/t20260202_5867947.shtml",
        r"湖北省省直事业单位2026年统一公开招聘工作人员公告",
        "湖北省人社厅", RecruitmentType.PUBLIC_INSTITUTION, "湖北省",
        single_notice=True, bulk=True,
    ),
    "suzhou_soe": Feed(
        "https://guozw.suzhou.gov.cn/gzw/ggl/list.shtml",
        r"20\d{2}年.*苏州市市属国有企业紧缺人才（岗位）目录",
        "苏州市国资委", RecruitmentType.SOE_LOCAL, "江苏省苏州市",
        seed="https://guozw.suzhou.gov.cn/gzw/ggl/202609/28ea1ecc756949348f2588a4a8d68b68.shtml", bulk=True,
    ),
    "yancheng_soe_2026": Feed(
        "https://jsycgzw.yancheng.gov.cn/col/col522/index.html",
        r"江苏省盐城市20\d{2}年国有企业引进优秀青年人才公告",
        "盐城市国资委", RecruitmentType.SOE_LOCAL, "江苏省盐城市",
        seed="https://jsycgzw.yancheng.gov.cn/art/2025/10/31/art_522_4377290.html", bulk=True,
    ),
    "jiangsu_institution": Feed(
        "https://jshrss.jiangsu.gov.cn/col/col93343/index.html",
        r"江苏省20\d{2}年省属事业单位统一公开招聘人员公告",
        "江苏省人社厅", RecruitmentType.PUBLIC_INSTITUTION, "江苏省",
        seed="https://jshrss.jiangsu.gov.cn/art/2026/3/18/art_93343_11743861.html", bulk=True,
    ),
    "pingdingshan_institution_2026": Feed(
        "https://rsj.pds.gov.cn/contents/13460/743644.html",
        r"2026年河南省（平顶山市）事业单位公开招聘联考公告",
        "平顶山市人社局", RecruitmentType.PUBLIC_INSTITUTION, "河南省平顶山市",
        single_notice=True, bulk=True,
    ),
    "luoyang_institution_2026": Feed(
        "https://www.ly.gov.cn/2026/04-22/1056394.html",
        r"中共洛阳市委组织部洛阳市人力资源和社会保障局2026年洛阳市市直事业单位公开招聘联考工作的公告",
        "洛阳市政府", RecruitmentType.PUBLIC_INSTITUTION, "河南省洛阳市", "oss.ly.gov.cn",
        single_notice=True, bulk=True,
    ),
    "ezhou_institution_2026": Feed(
        "https://www.ezhou.gov.cn/bsfw_0/ztfwcs/jy1/gkgz/wyk/202602/t20260213_751069.html",
        r"鄂州市事业单位2026年统一公开招聘工作人员公告",
        "鄂州市政府", RecruitmentType.PUBLIC_INSTITUTION, "湖北省鄂州市",
        single_notice=True, bulk=True,
    ),
    "huaian_soe": Feed(
        "https://gzw.huaian.gov.cn/col/14916_612632/index.html",
        r"淮安市市属国有企业20\d{2}年第[一二三四五六七八九十\d]+批公开招聘公告",
        "淮安市国资委", RecruitmentType.SOE_LOCAL, "江苏省淮安市",
        seed="https://gzw.huaian.gov.cn/col/14916_612632/art/17749728/1775009624045CgZdiNWQ.html", bulk=True,
    ),
    "yancheng_transport_2026": Feed(
        "https://jsycgzw.yancheng.gov.cn/col/col522/index.html",
        r"盐城市交通投资建设控股集团有限公司(?:20\d{2}年)?公开招聘公告",
        "盐城市国资委", RecruitmentType.SOE_LOCAL, "江苏省盐城市",
        seed="https://jsycgzw.yancheng.gov.cn/art/2026/9/17/art_522_4454409.html", bulk=True,
    ),
    "funing_soe_2026": Feed(
        "https://www.funing.gov.cn/art/2026/9/29/art_6617_4457862.html",
        r"阜宁县2026年度国有企业公开招聘工作人员通告",
        "阜宁县政府", RecruitmentType.SOE_LOCAL, "江苏省盐城市阜宁县",
        single_notice=True, bulk=True,
    ),
    "aba_soe_2026": Feed(
        "https://www.abazhou.gov.cn/abazhou/c109351/202608/d200ab8f2b54441d879ade02ca045202.shtml",
        r"中共阿坝州委组织部阿坝州人力资源和社会保障局阿坝藏族羌族自治州国有资产监督管理委员会关于2026年“石榴同心·智荟阿坝”第二批次公开招聘国有企业工作人员的公告",
        "阿坝州政府", RecruitmentType.SOE_LOCAL, "四川省阿坝藏族羌族自治州",
        single_notice=True, bulk=True,
    ),
    "huairou_soe_2027": Feed(
        "https://www.bjhr.gov.cn/zwgk/tzgg/202611/t20261123_4955743.html",
        r"北京市怀柔区2027年国有企业管培生公开招聘公告",
        "怀柔区政府", RecruitmentType.SOE_LOCAL, "北京市怀柔区",
        single_notice=True, bulk=True,
    ),
    "ganyu_soe_2026": Feed(
        "https://www.ganyu.gov.cn/gyqzf/gsgg/gsgg.html",
        r"连云港市赣榆农业发展集团有限公司及下属子公司20\d{2}年公开招聘工作人员公告",
        "赣榆区政府", RecruitmentType.SOE_LOCAL, "江苏省连云港市赣榆区",
        seed="https://www.ganyu.gov.cn/gyqzf/gsgg/content/4764e71a-68dd-4aa3-99a1-91259accc192.html", bulk=True,
    ),
    "hanzhong_institution_2026": Feed(
        "https://www.hanzhong.gov.cn/hzszf/zwgk/rsxx/sydwzl/202608/626fbdc7f30a49b0bdcb26843f3dad22.shtml",
        r"2026年下半年汉中市事业单位公开招聘工作人员公告",
        "汉中市政府", RecruitmentType.PUBLIC_INSTITUTION, "陕西省汉中市",
        single_notice=True, bulk=True,
    ),
    "guangan_institution_2026": Feed(
        "https://www.wusheng.gov.cn/zfxxgk/c112411/pc/content/content_2123586061647949824.html",
        r"广安市2026年下半年事业单位公开招聘工作人员公告",
        "武胜县政府", RecruitmentType.PUBLIC_INSTITUTION, "四川省广安市",
        single_notice=True, bulk=True,
    ),
    "aba_institution_2026": Feed(
        "https://abazhou.gov.cn/abazhou/c101965/202611/e0a399b6175a4f039bad83dceebe7fe3.shtml",
        r"阿坝州人力资源和社会保障局关于阿坝州事业单位2026年下半年公开招聘工作人员的公告",
        "阿坝州政府", RecruitmentType.PUBLIC_INSTITUTION, "四川省阿坝藏族羌族自治州",
        single_notice=True, bulk=True,
    ),
    "nanjing_institution_2026": Feed(
        "https://rsj.nanjing.gov.cn/njsrlzyhshbzj/202612/t20261203_6054590.html",
        r"南京市教育系统部分事业单位2026年12月公开招聘教师公告",
        "南京市人社局", RecruitmentType.PUBLIC_INSTITUTION, "江苏省南京市",
        single_notice=True, bulk=True,
    ),
    "zengcheng_institution_2027": Feed(
        "https://www.zc.gov.cn/zx/ztjj/rcfw/zpxx/",
        r"广州市增城区事业单位公开招聘20\d{2}年应届毕业生公告",
        "增城区政府", RecruitmentType.PUBLIC_INSTITUTION, "广东省广州市增城区",
        seed="https://www.zc.gov.cn/zx/ztjj/rcfw/zpxx/content/post_11083425.html", bulk=True,
    ),
}
BEIJING = ZoneInfo("Asia/Shanghai")
DATE = r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日(?:(\d{1,2})[:：](\d{2}))?"


class UnsupportedNotice(ValueError):
    """An individual notice has no supported table. Continue to the next notice."""


class OutsideWindow(Exception):
    """A normal skip on a rolling feed, not a broken page."""


def _rolling_window(text, published):
    text = re.sub(r"\s+", "", text)
    # Some schools omit the month after the first timestamp.
    text = re.sub(r"(\d{1,2}月)(\d{1,2}日\d{1,2}[:：]\d{2}[-—至]+)(\d{1,2}日)", r"\1\2\1\3", text)
    text = re.sub(r"(?<=日)[（(](?:周|星期)[一二三四五六日天][）)]", "", text)
    text = re.sub(r"(\d+月)(\d+日[-—至]+)(\d+日)", r"\1\2\1\3", text)
    text = re.sub(r"自公告发布之日起开始报名，报名截止时间为", "报名时间即日起至", text)
    text = re.sub(r"(\d{1,2})时(?:(\d{1,2})分)?", lambda m: f"{m[1]}:{int(m[2] or 0):02}", text)
    text = re.sub(r"报名、照片上传(?:，以及修改和补充信息)?|简历接收时间|线上报名(?=[:：])", "报名时间", text)
    text = re.sub(r"报名时间：本方案(?:有效期自发布之日起为期一年，)?报名截止日期至", "报名时间：即日起至", text)
    text = re.sub(r"应聘人员请于(?=20\d\d年\d+月\d+日\d+[:：]\d+[-—至])", "报名时间：", text)
    text = re.sub(
        r"报名时间[。:：为]?[从自]?(?:本?(?:招聘)?(?:方案|公告)?自?(?:发布|公布)之日|即日)起?至",
        "报名时间：即日起至", text,
    )
    text = re.sub(
        r"(?:报名(?:时间)?截[止至](?:时间|日期)?|简历截止投递时间|简历接收截至)[为到至:：]?",
        "报名截止时间：", text,
    )
    text = re.sub(
        r"(?:(?:应聘者|应聘人员|意向者)请于|请应聘人员于)(" + DATE + r")前(?=登录|将|填写|投递)",
        r"报名截止时间：\1", text,
    )
    if published:
        # Some portals omit both years, especially in the photo-upload timetable.
        def add_year(match):
            rollover = published.month == 12 and int(match[2]) == 1
            return f"{match[1]}{published.year + rollover}年{match[2]}月"

        text = re.sub(r"(报名(?:截止)?时间[：:为]?(?:即日起至)?)(\d{1,2})月", add_year, text)
    start, end = _window(text, published)
    if start and end and end < start:
        raise ValueError("公告报名起止时间顺序异常")
    return start, end


def _accepting(text, published, end, now):
    # Keep start NULL. Require a submission method as well as an application deadline.
    text = re.sub(r"\s+", "", text)
    return bool(published is not None and end is not None and published <= now <= end
                and re.search(r"报名方式|报名方法|报名流程|投递|网上报名|发送至|前登录|报名表|电子邮件|报名链接|简历", text)
                and not re.search(r"报名开始时间|开始报名|开放报名|报名起始时间|暂不受理|暂停报名", text))


def _window(text: str, published: datetime | None):
    text = re.sub(r"\s+", "", text).replace("∶", ":").replace("－", "-")
    text = re.sub(r"(?<=\d日)上午(?=\d)", "", text)
    text = re.sub(r"(?<=\d日)下午(\d{1,2})(?=[:：])", lambda m: str(
        int(m[1]) + 12 if 1 <= int(m[1]) <= 11 else int(m[1])
    ), text)
    text = re.sub(r"报名时间[:：](?:自?本?方案自?发布之日起至|本方案报名截止日期至)", "报名时间：即日起至", text)
    match = re.search(
        r"(?:提交报考申请。报考者可于|资格初审报考者可于|网络报名。应聘人员请于|"
        r"照片上传，以及修改和补充信息[:：]|报名以及修改和补充信息时间[:：]|"
        r"报名、材料及照片上传时间为|网上报名的方式，考生可于|(?:网上)?报名(?:截止)?时间[:：为]?)"
        r"(即日起至)?" + DATE + r"(?:(?:至|—|-|到)+" + DATE + r")?", text
    )
    if not match or not match[2]:
        return None, None
    year = int(match[2])

    def point(index, end=False):
        _, month, day, hour, minute = match.groups()[index:index+5]
        y = int(match.groups()[index] or year)
        if end and not match.groups()[index] and match[3] == "12" and int(month) == 1:
            y += 1
        if end and hour == "24" and int(minute) == 0:
            return datetime(y, int(month), int(day), tzinfo=BEIJING) + timedelta(days=1)
        clock = day_time(int(hour), int(minute)) if hour else (day_time.max if end else day_time.min)
        return datetime.combine(datetime(y, int(month), int(day)), clock, BEIJING)

    if match[8]:
        start, end = point(1), point(6, True)
        office = re.match(
            r"[，,](?:工作日)?上午(\d{1,2})[:：](\d{2})[-至]\d{1,2}[:：]\d{2}"
            r"[，,]下午\d{1,2}[:：]\d{2}[-至](\d{1,2})[:：](\d{2})", text[match.end():]
        )
        if office and not match[5] and not match[10]:
            start = start.replace(hour=int(office[1]), minute=int(office[2]))
            end = end.replace(hour=int(office[3]), minute=int(office[4]), second=0, microsecond=0)
        if end < start:
            raise ValueError("公告报名起止时间顺序异常")
        return start, end
    if match[1] or "截止" in match[0]:
        return published if match[1] else None, point(1, True)
    return None, None


def _meta(page, name):
    node = page.css_first(f'meta[name="{name}"]')
    return node.attributes.get("content") if node else None


def _links(page, base):
    for link in page.css("a[href]"):
        href = link.attributes.get("href")
        if href:
            label = link.attributes.get("title") or link.text(strip=True)
            yield link, re.sub(r"\s+", "", label), urljoin(base, href)


class OfficialJobs:
    parser_version = "official-jobs-v1"
    page_limit = 3 * 1024**2

    def __init__(self, client: httpx.AsyncClient, key: str, feed: Feed | None = None):
        self.client = client
        self.key = key
        self.feed = feed or FEEDS[key]
        self.rolling = self.feed.current or key in {"beijing_institution", "fujian_talent"}
        if self.feed.bulk:
            self.parser_version = "bulk-jobs-v1"
        elif self.rolling:
            self.parser_version = "rolling-jobs-v2" if key == "fujian_talent" else "rolling-jobs-v1"
        self.limit = 10 * 1024**2
        self.interval = 2.0
        self._last_request = 0.0
        self._robots = {}

    def _allowed(self, url: str):
        target = urlsplit(url)
        return (target.scheme == "https" and target.netloc in
                {urlsplit(self.feed.index).netloc, self.feed.attachment_host})

    async def _request(self, url: str, limit: int, robots=False, *, form=None):
        wait = self._last_request + self.interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()
        options = {}
        if form is not None:
            options = {"data": form, "headers": {"Referer": self.feed.index, "X-Requested-With": "XMLHttpRequest"}}
        async with self.client.stream("POST" if form is not None else "GET", url,
                                      follow_redirects=False, **options) as response:
            if robots and response.status_code in (404, 410):
                return b""
            if response.status_code in (401, 403, 412, 429) or response.is_redirect:
                raise SourceAccessBlockedError(f"来源返回 {response.status_code}，已暂停，请检查公开入口")
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    raise ValueError("公告或附件超过大小限制")
                data.extend(chunk)
            return bytes(data)

    async def _read(self, url: str, limit: int, *, form=None):
        if not self._allowed(url):
            raise ValueError("非指定官网的链接，已停止下载")
        host = urlsplit(url).netloc
        if host not in self._robots:
            rules = RobotFileParser()
            body = await self._request(urljoin(url, "/robots.txt"), 512 * 1024, robots=True)
            rules.parse(body.decode("utf-8", "replace").splitlines())
            self._robots[host] = rules
        rules = self._robots[host]
        agent = self.client.headers["user-agent"]
        if not rules.can_fetch(agent, url):
            raise SourceAccessBlockedError("robots.txt 禁止访问该路径")
        self.interval = max(self.interval, rules.crawl_delay(agent) or 0)
        if form is not None:
            return await self._request(url, limit, form=form)
        return await self._request(url, limit)

    async def _page(self, url):
        page = HTMLParser(await self._read(url, min(self.limit, self.page_limit)))
        if page.css_first('input[type="password"], iframe[src*="captcha"]') or re.search(
            r"访问验证|请完成安全验证|访问过于频繁|请输入验证码", page.text(strip=True)[:300]
        ):
            raise SourceAccessBlockedError("官网要求访问验证，已暂停")
        return page

    async def discover(self, cursor=None):
        if self.feed.single_notice:
            return [DiscoveredItem(source_item_id=identity(self.feed.index), url=self.feed.index)]
        page = await self._page(self.feed.index)
        items = {}
        if self.key == "huiyang_urban":
            # This portal publishes several independent notices inline at one URL.
            self.articles = {}
            for article in page.css(".position-list li.item"):
                heading = article.css_first(".title")
                if not heading:
                    continue
                title = re.sub(r"\s+", "", heading.text(strip=True))
                if not title.startswith(("招聘公告｜", "招聘公告|")):
                    continue
                title = title.removeprefix("招聘公告｜").removeprefix("招聘公告|")
                if re.fullmatch(self.feed.pattern, title):
                    key = identity(self.feed.index, title)
                    self.articles[key] = article.html
                    items[key] = DiscoveredItem(source_item_id=key, url=self.feed.index, title_hint=title)
            return list(items.values())
        pages = [page]
        if self.key in {"jiangsu_hiring", "sheyang_teachers", "sheyang_health_2027", "yancheng_doctors",
                        "yancheng_companies", "yancheng_health", "yancheng_soe_2026", "yancheng_transport_2026"}:
            for node in page.css('script[type="text/xml"]'):
                pages.append(HTMLParser(re.sub(r"<!\[CDATA\[|\]\]>", "", node.text())))
        if self.key == "beijing_institution":
            count = re.search(r"var\s+countPage\s*=\s*(\d+)", page.html)
            if count and "nextPage" in page.html:
                for number in range(1, min(int(count[1]), 3)):
                    pages.append(await self._page(urljoin(self.feed.index, f"index_{number}.html")))
        for number, listing in enumerate(pages):
            for _, title, url in _links(listing, self.feed.index):
                if self.key == "zengcheng_institution_2027" and url.startswith("http://www.zc.gov.cn/"):
                    url = "https://" + url.removeprefix("http://")
                if self.feed.current:
                    title = re.sub(r"20\d\d-\d\d-\d\d$", "", title)
                    if self.key == "jiangsu_hiring" and not urlsplit(url).path.startswith("/art/"):
                        continue
                if self._allowed(url) and re.fullmatch(self.feed.pattern, title):
                    key = identity(url)
                    items.setdefault(key, DiscoveredItem(
                        source_item_id=key, url=url, title_hint=title, cursor=str(number),
                    ))
        if self.feed.seed:
            # The most recent joint recruitment may have rolled off the first page.
            key = identity(self.feed.seed)
            items.setdefault(key, DiscoveredItem(source_item_id=key, url=self.feed.seed))
            if self.key == "fujian_talent" and datetime.now(BEIJING).year == 2026:
                return [items.pop(key), *items.values()]
        return list(items.values())

    def _dates(self, text, published):
        if self.key in {"yancheng_doctors", "yancheng_companies"}:
            window = re.search(
                r"(20\d\d年\d+月\d+日\d+[:：]\d+)开始报名[^。]{0,160}。"
                r"未开考的岗位，报名有效期截至(20\d\d年\d+月\d+日\d+[:：]\d+)", re.sub(r"\s+", "", text),
            )
            if window:
                return _rolling_window(f"报名时间：{window[1]}至{window[2]}", published)
        return (_rolling_window if self.rolling else _window)(text, published)

    async def fetch(self, item: DiscoveredItem):
        url = str(item.url)
        page = (HTMLParser(self.articles[item.source_item_id]) if self.key == "huiyang_urban"
                else await self._page(url))
        title = _meta(page, "ArticleTitle") or item.title_hint
        if not title or not re.fullmatch(self.feed.pattern, re.sub(r"\s+", "", title)):
            raise UnsupportedNotice("公告标题与栏目不匹配")
        if self.key in {"tibet_central_2026", "huairou_soe_2027", "chongqing_soe"}:
            # The public template stores a literal attachment anchor. Never execute its scripts.
            for script in page.css("script"):
                for anchor in re.findall(r'<a href="\./P\d+\.(?:xlsx?|docx)">[^<>]{1,140}</a>', script.text()):
                    page.body.insert_child(HTMLParser(anchor).css_first("a"))
        for node in page.css("script, style"):
            node.decompose()
        if self.key == "chengtong_hq":
            text = "\n".join(p.text(strip=True) for p in page.css("p"))
        else:
            main = page.css_first(".TRS_UEDITOR, .time_ap") or page.root
            text = re.sub(r"\s+", " ", main.text(separator=" ", strip=True))
        published = (_meta(page, "PubDate") or "").replace("∶", ":").strip() or None
        if self.key == "cscec_second":
            # The template's PubDate predates the actual article. Ignore staff-only transfers.
            compact = re.sub(r"\s+", "", text)
            if re.search(r"面向(?:全局|局内|内部|集团内部)|内部竞聘|仅限内部", compact):
                raise OutsideWindow
            date_match = re.search(r"发布日期[：:](20\d\d-\d\d-\d\d)", compact)
            published = date_match[1] if date_match else None
        if self.key in ("cscec_development", "qingdao_hiring") and not published:
            match = re.search(r"(?:发布)?日期[：:]\s*(20\d\d-\d\d-\d\d)", page.text(strip=True))
            published = match[1] if match else None
        if self.rolling:
            try:
                date = datetime.fromisoformat(published).replace(tzinfo=BEIJING) if published else None
                start, end = self._dates(text, date)
            except ValueError as exc:
                raise UnsupportedNotice(f"无法识别报名时间：{title}") from exc
            now = datetime.now(UTC)
            older_page = self.key == "beijing_institution" and item.cursor not in (None, "0")
            if (self.feed.current or older_page or self.key == "fujian_talent") and not (
                start and end or _accepting(text, date, end, now)
            ):
                raise OutsideWindow
            if end and end < now:
                raise OutsideWindow
        files = {}
        fujian = self.key == "fujian_talent"
        if self.key != "chengtong_hq" and not (fujian and main.css_first("table")):
            remaining = self.limit
            for node, label, href in _links(page, url):
                if self.key == "yancheng_health":
                    # A previous year's workbook is linked from the same article.
                    year = re.search(r"20\d{2}年", title)
                    file_year = re.search(r"20\d{2}年", label)
                    if year and file_year and year[0] != file_year[0]:
                        continue
                if self.key == "hunan_exam":
                    label = node.parent.text(strip=True)
                target = urlsplit(href)
                if (self.feed.bulk or self.feed.current) and target.scheme == "http" and target.netloc == urlsplit(url).netloc:
                    href = target._replace(scheme="https").geturl()
                is_excel = target.path.lower().endswith((".xls", ".xlsx"))
                if (self.feed.bulk or self.feed.current) and target.path == "/module/download/downfile.jsp":
                    is_excel = re.fullmatch(r"classid=0&filename=[\da-fA-F]{32}\.xlsx?", target.query)
                is_word = self.feed.current and target.path.lower().endswith(".docx")
                if not (is_excel or is_word) or href in files:
                    continue
                current_label = self.feed.current and re.search(
                    r"岗位(?:情况表|汇总表|职责|简介表)|招聘计划|招聘.*简章|招聘公告附件", label
                )
                if not current_label and not re.search(
                    r"岗位(?:信息|需求|计划|表|及要求|明细|和?条件|）目录|一览表)|管培生招聘岗位|"
                    r"招聘计划表|招考简章|招录职位表|招聘职位表|职位及要求表|公务员.*职位表", label
                ):
                    continue
                if len(files) >= 6:
                    raise ValueError("公告中的职位表数量超过限制")
                data = await self._read(href, remaining)
                remaining -= len(data)
                files[href] = {"label": label, "data": base64.b64encode(data).decode("ascii")}
            if not files and self.key not in {"shanghai_hiring", "sichuan_soe", "cscec_second"}:
                raise UnsupportedNotice(f"未找到支持的岗位表：{title}")
        snapshot = {"title": title, "published": published, "text": text, "files": files}
        if self.key == "fujian_talent":
            snapshot["tables"] = [table.html for table in main.css("table")]
        return RawPayload(
            source_item_id=item.source_item_id, source_url=item.url, canonical_url=item.url,
            fetched_at=datetime.now(UTC), http_status=200, content_type="application/json",
            body=json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode(),
        )

    async def parse(self, payload: RawPayload):
        doc = json.loads(payload.body)
        text, title = doc["text"], doc["title"]
        published = (datetime.fromisoformat(doc["published"]).replace(tzinfo=BEIJING)
                     if doc["published"] else None)
        year_match = re.search(r"(20\d{2})[年届]", title)
        year = int(year_match[1]) if year_match else published.year if published else None
        start, end = self._dates(text, published)
        positions = []
        if self.key == "chengtong_hq":
            positions = parse_chengtong(text, self.feed.organization)
        elif self.key == "fujian_talent" and doc["tables"]:
            positions = parse_notice_tables(doc["tables"], title)
        elif self.key == "shanghai_hiring" and not doc["files"]:
            positions = parse_shanghai_text(text, title)
        elif self.key in {"sichuan_soe", "cscec_second"} and not doc["files"]:
            positions = parse_enterprise_text(text, title, self.key)
        for href, file in doc["files"].items():
            try:
                data = base64.b64decode(file["data"])
                if self.feed.current or self.key == "fujian_talent":
                    is_word = urlsplit(href).path.lower().endswith(".docx")
                    positions.extend(parse_current_book(self.key, data, title, self.feed.region, is_word))
                elif self.feed.bulk:
                    positions.extend(parse_bulk_book(self.key, data, self.feed.region, file["label"]))
                else:
                    positions.extend(parse_book(self.key, data, self.feed.region, file["label"]))
            except (BadZipFile, InvalidFileException, XLRDError, KeyError) as exc:
                raise ValueError(f"无法读取岗位表附件：{file['label'][:100]}") from exc
        if not positions or len({p.source_position_id for p in positions}) != len(positions):
            raise ValueError("岗位为空或岗位标识重复，未写入该公告")
        batch = (f"{self.key}-{year}" if self.feed.category == RecruitmentType.CIVIL_SERVICE_PROVINCE
                 else f"{self.key}-{payload.source_item_id}")
        status = RecruitmentStatus.UNKNOWN
        if self.key in {"yancheng_doctors", "yancheng_companies"} and end and "开考即停止" in re.sub(r"\s+", "", text):
            # The common end date is only an upper bound. Individual units close independently.
            for position in positions:
                position.other_requirements = "；".join(filter(None, [
                    position.other_requirements,
                    f"分岗位开考即停止报名，最晚 {end:%Y-%m-%d %H:%M}，请向招聘单位确认余缺。",
                ]))
            start = end = None
        if doc["files"] and "招满即止" in text:
            for position in positions:
                position.other_requirements = "；".join(filter(None, [
                    position.other_requirements, "招满即止，请向单位核实剩余名额。",
                ]))
        if self.rolling and not start and _accepting(text, published, end, payload.fetched_at):
            status = RecruitmentStatus.OPEN
            for position in positions:
                position.other_requirements = "；".join(filter(None, [
                    position.other_requirements, "公告仅列报名截止时间，按投递说明推定正在受理，请向单位核实。",
                ]))
        return ParsedRecruitment(
            source_item_id=payload.source_item_id, source_batch_id=batch, title=title,
            organization_name=self.feed.organization, organization_type=self.feed.category.value,
            recruitment_type=self.feed.category, source_url=payload.source_url,
            publish_at=published, year=year, application_start_at=start, application_end_at=end,
            status=effective_status(status, start, end, datetime.now(UTC)),
            positions=positions,
        )

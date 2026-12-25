import sys; sys.dont_write_bytecode = True
"""Pure-stdlib synthetic Marine Biogeochemistry & CTD Hydrography PPTX + embedded .xlsx builder."""

import io
import zipfile
from pathlib import Path
from typing import Dict

from core import atomic_write_bytes


def _zip_bytes(members: Dict[str, bytes]) -> bytes:
    """Build a deterministic ZIP archive with fixed timestamps."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(members.keys()):
            info = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, members[name])
    return buf.getvalue()


def build_embedded_ctd_xlsx_bytes() -> bytes:
    """Create a realistic embedded .xlsx workbook containing Mariana Trench salinity data and Excel formula cells."""
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n'
        '  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        '  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>\n'
        "</Types>\n"
    ).encode("utf-8")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        "  <sheets>\n"
        '    <sheet name="TrenchCTD" sheetId="1" r:id="rId1"/>\n'
        "  </sheets>\n"
        "</workbook>\n"
    ).encode("utf-8")

    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Shared strings: 0=Depth, 1=Salinity_PSU, 2=Derived_Ref, 3=2000m, 4=4000m, 5=6000m, 6=Check_Sum
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="7" uniqueCount="7">\n'
        "  <si><t>Depth</t></si>\n"
        "  <si><t>Salinity_PSU</t></si>\n"
        "  <si><t>Derived_Ref</t></si>\n"
        "  <si><t>2000m</t></si>\n"
        "  <si><t>4000m</t></si>\n"
        "  <si><t>6000m</t></si>\n"
        "  <si><t>Check_Sum</t></si>\n"
        "</sst>\n"
    ).encode("utf-8")

    # Cells B2:B4 are editable raw CTD measurements; C2:C4 and B5 are protected Excel formula cells!
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">\n'
        "  <sheetData>\n"
        '    <row r="1">\n'
        '      <c r="A1" t="s"><v>0</v></c>\n'
        '      <c r="B1" t="s"><v>1</v></c>\n'
        '      <c r="C1" t="s"><v>2</v></c>\n'
        "    </row>\n"
        '    <row r="2">\n'
        '      <c r="A2" t="s"><v>3</v></c>\n'
        '      <c r="B2"><v>34.68</v></c>\n'
        '      <c r="C2"><f>AVERAGE(B2:B4)</f><v>34.70</v></c>\n'
        "    </row>\n"
        '    <row r="3">\n'
        '      <c r="A3" t="s"><v>4</v></c>\n'
        '      <c r="B3"><v>34.70</v></c>\n'
        '      <c r="C3"><f>B3-B2</f><v>0.02</v></c>\n'
        "    </row>\n"
        '    <row r="4">\n'
        '      <c r="A4" t="s"><v>5</v></c>\n'
        '      <c r="B4"><v>34.72</v></c>\n'
        '      <c r="C4"><f>MAX(B2:B4)</f><v>34.72</v></c>\n'
        "    </row>\n"
        '    <row r="5">\n'
        '      <c r="A5" t="s"><v>6</v></c>\n'
        '      <c r="B5"><f>SUM(B2:B4)</f><v>104.10</v></c>\n'
        "    </row>\n"
        "  </sheetData>\n"
        "</worksheet>\n"
    ).encode("utf-8")

    return _zip_bytes(
        {
            "[Content_Types].xml": ct_xml,
            "_rels/.rels": root_rels,
            "xl/workbook.xml": wb_xml,
            "xl/_rels/workbook.xml.rels": wb_rels,
            "xl/sharedStrings.xml": ss_xml,
            "xl/worksheets/sheet1.xml": sheet1_xml,
        }
    )


def build_ocean_expedition_pptx(target_path: Path) -> Path:
    """
    Build a 5-slide Marine Biogeochemistry / CTD Hydrography / Multibeam Sonar PPTX in pure stdlib.

    Slide 1: Multi-run styled briefing title & cross-run hyperlink + slidenum field + normAutofit/spAutoFit + notesSlide1.
    Slide 2: Acoustic backscatter & dissolved oxygen native table + slidenum field + normAutofit (MISSING notesSlide!).
    Slide 3: Deep-sea trench salinity bar chart + embedded TrenchCTD .xlsx with 4 formula cells + slidenum field.
    Slide 4: Untouched ROV Jason II calibration reference (carries normAutofit/spAutoFit to verify zero-drift preservation).
    Slide 5: Removable cruise appendix slide (supports delete_slide and reorder_slides verification).
    """
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Default Extension="xlsx" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"/>\n'
        '  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>\n'
        '  <Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>\n'
        '  <Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>\n'
        '  <Override PartName="/ppt/notesMasters/notesMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"/>\n'
        '  <Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>\n'
        '  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>\n'
        '  <Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>\n'
        '  <Override PartName="/ppt/slides/slide3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>\n'
        '  <Override PartName="/ppt/slides/slide4.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>\n'
        '  <Override PartName="/ppt/slides/slide5.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>\n'
        '  <Override PartName="/ppt/notesSlides/notesSlide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>\n'
        '  <Override PartName="/ppt/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>\n'
        "</Types>\n"
    ).encode("utf-8")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    pres_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        '  <p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>\n'
        '  <p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>\n'
        "  <p:sldIdLst>\n"
        '    <p:sldId id="256" r:id="rId3"/>\n'
        '    <p:sldId id="257" r:id="rId4"/>\n'
        '    <p:sldId id="258" r:id="rId5"/>\n'
        '    <p:sldId id="259" r:id="rId6"/>\n'
        '    <p:sldId id="260" r:id="rId7"/>\n'
        "  </p:sldIdLst>\n"
        '  <p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>\n'
        '  <p:notesSz cx="6858000" cy="9144000"/>\n'
        "</p:presentation>\n"
    ).encode("utf-8")

    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="notesMasters/notesMaster1.xml"/>\n'
        '  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>\n'
        '  <Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>\n'
        '  <Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>\n'
        '  <Relationship Id="rId6" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide4.xml"/>\n'
        '  <Relationship Id="rId7" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide5.xml"/>\n'
        '  <Relationship Id="rId8" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="AbyssalMarine">\n'
        "  <a:themeElements>\n"
        '    <a:clrScheme name="AbyssalPalette">\n'
        '      <a:dk1><a:srgbClr val="0B2545"/></a:dk1>\n'
        '      <a:lt1><a:srgbClr val="F8FAFC"/></a:lt1>\n'
        '      <a:dk2><a:srgbClr val="134074"/></a:dk2>\n'
        '      <a:lt2><a:srgbClr val="EEF4ED"/></a:lt2>\n'
        '      <a:accent1><a:srgbClr val="136F63"/></a:accent1>\n'
        '      <a:accent2><a:srgbClr val="1D3557"/></a:accent2>\n'
        '      <a:accent3><a:srgbClr val="457B9D"/></a:accent3>\n'
        '      <a:accent4><a:srgbClr val="A8DADC"/></a:accent4>\n'
        '      <a:accent5><a:srgbClr val="E63946"/></a:accent5>\n'
        '      <a:accent6><a:srgbClr val="2A9D8F"/></a:accent6>\n'
        '      <a:hlink><a:srgbClr val="005F73"/></a:hlink>\n'
        '      <a:folHlink><a:srgbClr val="0A9396"/></a:folHlink>\n'
        "    </a:clrScheme>\n"
        '    <a:fontScheme name="OceanFonts">\n'
        '      <a:majorFont><a:latin typeface="Calibri"/></a:majorFont>\n'
        '      <a:minorFont><a:latin typeface="Calibri"/></a:minorFont>\n'
        "    </a:fontScheme>\n"
        '    <a:fmtScheme name="OceanFmt"><a:fillStyleLst/><a:lnStyleLst/><a:effectStyleLst/><a:bgFillStyleLst/></a:fmtScheme>\n'
        "  </a:themeElements>\n"
        "</a:theme>\n"
    ).encode("utf-8")

    master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>\n"
        '  <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>\n'
        '  <p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>\n'
        "</p:sldMaster>\n"
    ).encode("utf-8")

    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    layout_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="obj">\n'
        "  <p:cSld name=\"OceanContent\"><p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sldLayout>\n"
    ).encode("utf-8")

    layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    notes_master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:notesMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>\n"
        '  <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>\n'
        "</p:notesMaster>\n"
    ).encode("utf-8")

    notes_master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Slide 1: Cross-run bold/italic/color text, external hyperlink, dynamic slidenum field, normAutofit + spAutoFit
    slide1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>\n'
        "    <p:grpSpPr/>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="2" name="Expedition Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="914400"/></a:xfrm></p:spPr>\n'
        "      <p:txBody>\n"
        '        <a:bodyPr><a:normAutofit fontScale="90000"/></a:bodyPr><a:lstStyle/>\n'
        "        <a:p><a:r><a:rPr lang=\"en-US\" b=\"1\" sz=\"2800\"><a:solidFill><a:srgbClr val=\"0B2545\"/></a:solidFill></a:rPr>"
        "<a:t>Mariana Trench Hadal CTD &amp; Multibeam Sonar Briefing</a:t></a:r></a:p>\n"
        "      </p:txBody>\n"
        "    </p:sp>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="3" name="Cruise Metadata Box"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="1371600"/><a:ext cx="8229600" cy="3200400"/></a:xfrm></p:spPr>\n'
        "      <p:txBody>\n"
        "        <a:bodyPr><a:spAutoFit/></a:bodyPr><a:lstStyle/>\n"
        "        <a:p>\n"
        '          <a:r><a:rPr lang="en-US" b="1" sz="1800"><a:solidFill><a:srgbClr val="0B2545"/></a:solidFill></a:rPr><a:t xml:space="preserve">R/V Kilo Moana — </a:t></a:r>\n'
        '          <a:r><a:rPr lang="en-US" i="1" sz="1800"><a:solidFill><a:srgbClr val="136F63"/></a:solidFill></a:rPr><a:t xml:space="preserve">CTD Cast 04 </a:t></a:r>\n'
        '          <a:r><a:rPr lang="en-US" sz="1800"><a:solidFill><a:srgbClr val="005F73"/></a:solidFill><a:hlinkClick r:id="rId2"/></a:rPr><a:t>BCO-DMO Station Alpha</a:t></a:r>\n'
        '          <a:r><a:rPr lang="en-US" sz="1400"/><a:t xml:space="preserve"> | Slide </a:t></a:r>\n'
        '          <a:fld id="{A1000000-0000-0000-0000-000000000001}" type="slidenum"><a:rPr lang="en-US" sz="1400"/><a:t>1</a:t></a:fld>\n'
        "        </a:p>\n"
        "      </p:txBody>\n"
        "    </p:sp>\n"
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sld>\n"
    ).encode("utf-8")

    slide1_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://www.bco-dmo.org/dataset/mariana-ctd-04" TargetMode="External"/>\n'
        '  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    notes1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>\n'
        '    <p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US"/><a:t>Initial shipboard watchstander briefing.</a:t></a:r></a:p></p:txBody></p:sp>\n'
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:notes>\n"
    ).encode("utf-8")

    notes1_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Slide 2: Acoustic backscatter & dissolved oxygen native table, normAutofit, slidenum field, MISSING notesSlide
    def _tc(text: str, bold: bool = False) -> str:
        b_attr = ' b="1"' if bold else ""
        return (
            '<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>'
            '<a:rPr lang="en-US" sz="1400"'
            + b_attr
            + "/><a:t>"
            + text
            + "</a:t></a:r></a:p></a:txBody><a:tcPr/></a:tc>"
        )

    slide2_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>\n'
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="2" name="Table Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="700000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr><a:normAutofit/></a:bodyPr><a:lstStyle/>'
        '<a:p><a:r><a:rPr lang="en-US" b="1" sz="2400"/><a:t>Multibeam Acoustic Backscatter &amp; Dissolved Oxygen</a:t></a:r></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "    <p:graphicFrame>\n"
        '      <p:nvGraphicFramePr><p:cNvPr id="4" name="Backscatter Table"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>\n'
        '      <p:xfrm><a:off x="457200" y="1200000"/><a:ext cx="8229600" cy="3600000"/></p:xfrm>\n'
        '      <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">\n'
        "        <a:tbl>\n"
        "          <a:tblPr firstRow=\"1\" bandRow=\"1\"/>\n"
        '          <a:tblGrid><a:gridCol w="2057400"/><a:gridCol w="2057400"/><a:gridCol w="2057400"/><a:gridCol w="2057400"/></a:tblGrid>\n'
        '          <a:tr h="500000">'
        + _tc("Station", True)
        + _tc("Depth (m)", True)
        + _tc("Backscatter (dB)", True)
        + _tc("DO (umol/kg)", True)
        + "</a:tr>\n"
        '          <a:tr h="500000">'
        + _tc("MT-01")
        + _tc("4500")
        + _tc("-68.4")
        + _tc("156.2")
        + "</a:tr>\n"
        '          <a:tr h="500000">'
        + _tc("MT-02")
        + _tc("6200")
        + _tc("-71.9")
        + _tc("151.8")
        + "</a:tr>\n"
        '          <a:tr h="500000">'
        + _tc("MT-03")
        + _tc("8900")
        + _tc("-74.5")
        + _tc("148.0")
        + "</a:tr>\n"
        "        </a:tbl>\n"
        "      </a:graphicData></a:graphic>\n"
        "    </p:graphicFrame>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="5" name="Footer Slide Number"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="8000000" y="6200000"/><a:ext cx="600000" cy="300000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{A1000000-0000-0000-0000-000000000002}" type="slidenum"><a:rPr lang="en-US" sz="1200"/><a:t>2</a:t></a:fld></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sld>\n"
    ).encode("utf-8")

    slide2_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Slide 3: Trench salinity native chart + embedded .xlsx
    slide3_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>\n'
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="2" name="Chart Slide Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="700000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US" b="1" sz="2400"/><a:t>Hadal Trench Practical Salinity Profile</a:t></a:r></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "    <p:graphicFrame>\n"
        '      <p:nvGraphicFramePr><p:cNvPr id="6" name="Trench Salinity Chart"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>\n'
        '      <p:xfrm><a:off x="457200" y="1100000"/><a:ext cx="8229600" cy="4500000"/></p:xfrm>\n'
        '      <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">\n'
        '        <c:chart r:id="rId2"/>\n'
        "      </a:graphicData></a:graphic>\n"
        "    </p:graphicFrame>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="5" name="Footer Slide Number"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="8000000" y="6200000"/><a:ext cx="600000" cy="300000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{A1000000-0000-0000-0000-000000000003}" type="slidenum"><a:rPr lang="en-US" sz="1200"/><a:t>3</a:t></a:fld></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sld>\n"
    ).encode("utf-8")

    slide3_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    chart1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        "  <c:chart>\n"
        "    <c:plotArea>\n"
        "      <c:barChart>\n"
        '        <c:barDir val="col"/>\n'
        '        <c:grouping val="clustered"/>\n'
        "        <c:ser>\n"
        '          <c:idx val="0"/><c:order val="0"/>\n'
        "          <c:tx><c:strRef><c:f>TrenchCTD!$B$1</c:f><c:strCache><c:ptCount val=\"1\"/><c:pt idx=\"0\"><c:v>Salinity_PSU</c:v></c:pt></c:strCache></c:strRef></c:tx>\n"
        "          <c:cat><c:strRef><c:f>TrenchCTD!$A$2:$A$4</c:f><c:strCache><c:ptCount val=\"3\"/>"
        '<c:pt idx="0"><c:v>2000m</c:v></c:pt><c:pt idx="1"><c:v>4000m</c:v></c:pt><c:pt idx="2"><c:v>6000m</c:v></c:pt>'
        "</c:strCache></c:strRef></c:cat>\n"
        "          <c:val><c:numRef><c:f>TrenchCTD!$B$2:$B$4</c:f><c:numCache><c:ptCount val=\"3\"/>"
        '<c:pt idx="0"><c:v>34.68</c:v></c:pt><c:pt idx="1"><c:v>34.70</c:v></c:pt><c:pt idx="2"><c:v>34.72</c:v></c:pt>'
        "</c:numCache></c:numRef></c:val>\n"
        "        </c:ser>\n"
        "        <c:ser>\n"
        '          <c:idx val="1"/><c:order val="1"/>\n'
        "          <c:tx><c:strRef><c:f>TrenchCTD!$C$1</c:f><c:strCache><c:ptCount val=\"1\"/><c:pt idx=\"0\"><c:v>Derived_Ref</c:v></c:pt></c:strCache></c:strRef></c:tx>\n"
        "          <c:cat><c:strRef><c:f>TrenchCTD!$A$2:$A$4</c:f><c:strCache><c:ptCount val=\"3\"/>"
        '<c:pt idx="0"><c:v>2000m</c:v></c:pt><c:pt idx="1"><c:v>4000m</c:v></c:pt><c:pt idx="2"><c:v>6000m</c:v></c:pt>'
        "</c:strCache></c:strRef></c:cat>\n"
        "          <c:val><c:numRef><c:f>TrenchCTD!$C$2:$C$4</c:f><c:numCache><c:ptCount val=\"3\"/>"
        '<c:pt idx="0"><c:v>34.70</c:v></c:pt><c:pt idx="1"><c:v>0.02</c:v></c:pt><c:pt idx="2"><c:v>34.72</c:v></c:pt>'
        "</c:numCache></c:numRef></c:val>\n"
        "        </c:ser>\n"
        "      </c:barChart>\n"
        "    </c:plotArea>\n"
        "  </c:chart>\n"
        '  <c:externalData r:id="rId1"/>\n'
        "</c:chartSpace>\n"
    ).encode("utf-8")

    chart1_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/package" Target="../embeddings/Microsoft_Excel_Worksheet1.xlsx"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Slide 4: Untouched ROV Jason II calibration slide (retains normAutofit & spAutoFit!)
    slide4_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>\n'
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="2" name="ROV Calibration Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="700000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr><a:normAutofit fontScale="85000"/></a:bodyPr><a:lstStyle/>'
        '<a:p><a:r><a:rPr lang="en-US" b="1" sz="2400"/><a:t>ROV Jason II Optical &amp; Seabird 911plus Calibration</a:t></a:r></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="3" name="Calibration Constants"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="1371600"/><a:ext cx="8229600" cy="3000000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr><a:spAutoFit/></a:bodyPr><a:lstStyle/>'
        '<a:p><a:r><a:rPr lang="en-US" sz="1800"/><a:t>Locked reference calibration constants — do not alter.</a:t></a:r></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="5" name="Footer Slide Number"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="8000000" y="6200000"/><a:ext cx="600000" cy="300000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{A1000000-0000-0000-0000-000000000004}" type="slidenum"><a:rPr lang="en-US" sz="1200"/><a:t>4</a:t></a:fld></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sld>\n"
    ).encode("utf-8")

    slide4_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    # Slide 5: Removable Appendix slide
    slide5_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">\n'
        "  <p:cSld><p:spTree>\n"
        '    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>\n'
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="2" name="Appendix Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="700000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US" b="1" sz="2400"/><a:t>Legacy Transit Appendix (Superseded)</a:t></a:r></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "    <p:sp>\n"
        '      <p:nvSpPr><p:cNvPr id="5" name="Footer Slide Number"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>\n'
        '      <p:spPr><a:xfrm><a:off x="8000000" y="6200000"/><a:ext cx="600000" cy="300000"/></a:xfrm></p:spPr>\n'
        '      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{A1000000-0000-0000-0000-000000000005}" type="slidenum"><a:rPr lang="en-US" sz="1200"/><a:t>5</a:t></a:fld></a:p></p:txBody>\n'
        "    </p:sp>\n"
        "  </p:spTree></p:cSld>\n"
        "  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>\n"
        "</p:sld>\n"
    ).encode("utf-8")

    slide5_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    pptx_bytes = _zip_bytes(
        {
            "[Content_Types].xml": ct_xml,
            "_rels/.rels": root_rels,
            "ppt/presentation.xml": pres_xml,
            "ppt/_rels/presentation.xml.rels": pres_rels,
            "ppt/theme/theme1.xml": theme_xml,
            "ppt/slideMasters/slideMaster1.xml": master_xml,
            "ppt/slideMasters/_rels/slideMaster1.xml.rels": master_rels,
            "ppt/slideLayouts/slideLayout1.xml": layout_xml,
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels": layout_rels,
            "ppt/notesMasters/notesMaster1.xml": notes_master_xml,
            "ppt/notesMasters/_rels/notesMaster1.xml.rels": notes_master_rels,
            "ppt/slides/slide1.xml": slide1_xml,
            "ppt/slides/_rels/slide1.xml.rels": slide1_rels,
            "ppt/notesSlides/notesSlide1.xml": notes1_xml,
            "ppt/notesSlides/_rels/notesSlide1.xml.rels": notes1_rels,
            "ppt/slides/slide2.xml": slide2_xml,
            "ppt/slides/_rels/slide2.xml.rels": slide2_rels,
            "ppt/slides/slide3.xml": slide3_xml,
            "ppt/slides/_rels/slide3.xml.rels": slide3_rels,
            "ppt/charts/chart1.xml": chart1_xml,
            "ppt/charts/_rels/chart1.xml.rels": chart1_rels,
            "ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx": build_embedded_ctd_xlsx_bytes(),
            "ppt/slides/slide4.xml": slide4_xml,
            "ppt/slides/_rels/slide4.xml.rels": slide4_rels,
            "ppt/slides/slide5.xml": slide5_xml,
            "ppt/slides/_rels/slide5.xml.rels": slide5_rels,
        }
    )
    atomic_write_bytes(target_path, pptx_bytes)
    return target_path


__all__ = [
    "build_embedded_ctd_xlsx_bytes",
    "build_ocean_expedition_pptx",
]

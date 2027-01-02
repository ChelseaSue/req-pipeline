"""软件研发工作台 look (UI v4 样式规范, v5 frame: side bar with the four blocks + top bar): colours, type, spacing and the few custom components (status chips, stage bar,
bar charts), as one stylesheet added to every page. Quasar widgets are restyled here rather than one by one."""

PRIMARY = "#2457D6"

# a screen with code on it: the mark beside the name, and the icon of the window and the task bar (readable at 16 px)
LOGO = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32">
<rect width="32" height="32" rx="8" fill="{PRIMARY}"/>
<g fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
<rect x="5.5" y="7" width="21" height="14.5" rx="2.5"/><path d="M12.5 25.5h7M16 21.5v4"/>
<path d="M13 11.5l-3 2.8 3 2.8M19 11.5l3 2.8-3 2.8"/></g></svg>"""

CSS = r"""
:root{
  --bg:#F5F7FB; --panel:#FFFFFF; --text:#17243A; --muted:#4F6077; --line:#DCE4EF; --primary:#2457D6;
  --primary-soft:#E8EEFC; --head:#EEF2F8;
  --blue-bg:#E6EEFF; --blue:#2457D6; --amber-bg:#FFF1D6; --amber:#8A4B00; --purple-bg:#EFE7FB; --purple:#5B3596;
  --red-bg:#FDE8E8; --red:#B42318; --green-bg:#E3F4E8; --green:#17663A; --grey-bg:#EEF1F6; --grey:#4F6077;
}
body,.q-page,.nicegui-content{background:var(--bg)!important;color:var(--text);
  font-family:"Microsoft YaHei","微软雅黑","PingFang SC",sans-serif;font-size:15px}
.nicegui-content{padding:0!important}
a{color:var(--primary)}

/* side bar: brand, the four blocks, 项目信息 at the bottom */
.wb-side{background:#fff!important;padding:0!important}
.wb-side .q-drawer__content{overflow-x:hidden;padding:0!important}
.wb-brand{font-size:18px;font-weight:700;color:var(--text);gap:10px;height:68px;padding:0 16px;
  border-bottom:1px solid var(--line);width:100%;white-space:nowrap}
.wb-logo{width:32px;height:32px;flex:none} .wb-logo svg{display:block}
.wb-blocks{padding:16px 12px}
.wb-side-foot{border-top:1px solid var(--line)}
.wb-side-sep{border-top:1px solid var(--line);margin:8px 4px}
.wb-block{display:flex;gap:14px;width:100%;padding:12px 16px;border-radius:10px;color:var(--muted);font-size:17px;
  text-decoration:none;position:relative}
.wb-block:hover{background:#F3F6FC}
.wb-block.on{background:var(--primary-soft);color:var(--primary);font-weight:700}
.wb-block.on:before{content:"";position:absolute;left:-12px;top:10px;bottom:10px;width:4px;border-radius:2px;
  background:var(--primary)}
.wb-block.off{color:#A3AFC2;cursor:not-allowed}
.wb-block.off:hover{background:transparent}

/* top bar: the block's pages as one segmented control (user choice 2027-01-01); a block with one page shows its name only */
.wb-header{background:#fff!important;color:var(--text)!important;height:68px;border-bottom:1px solid var(--line);
  box-shadow:none!important;padding:0 32px}
.wb-nav{min-width:0;flex-shrink:1;overflow-x:auto;scrollbar-width:none;gap:4px;padding:4px;border-radius:12px;background:#EAEFF7}
.wb-nav>*{color:var(--muted);text-decoration:none;font-size:16px;padding:0 22px;height:42px;display:flex;flex:none;white-space:nowrap;
  align-items:center;border-radius:9px}
.wb-nav>a:hover{background:#DFE7F3}
.wb-nav>.active{color:var(--primary);font-weight:700;background:#fff;box-shadow:0 1px 4px rgba(23,36,58,.16)}
.wb-nav-one{background:transparent;padding:0} .wb-nav-one>.active{color:var(--text);font-size:18px;padding:0 8px;box-shadow:none}
.wb-top-side{flex:1 1 0}                                                /* as wide as the other side: the titles stay in the middle */
.wb-top-side .q-btn{white-space:nowrap;flex:none}
.wb-history{flex:none;margin:0 0 0 -10px}
.wb-history .q-btn{color:var(--muted)!important;min-height:40px!important;min-width:40px!important;padding:0!important}
.wb-no-back .wb-back,.wb-no-forward .wb-forward{opacity:.35;pointer-events:none}
.wb-menu-btn{display:none!important;color:var(--text)!important;min-height:40px!important;padding:0 8px!important}

/* page */
.wb-page{width:100%;max-width:1480px;margin:0 auto;padding:28px 32px 48px;gap:20px}
.wb-title{font-size:32px;font-weight:700;line-height:1.2;color:var(--text)}
.wb-h2{font-size:19px;font-weight:700;color:var(--text)}
.wb-muted{color:var(--muted)}
.wb-small{font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.wb-warn,.wb-small.wb-warn{color:#C2410C;font-weight:600;overflow-wrap:anywhere}            /* after .wb-small, whose grey would win otherwise */
html:not(.wb-online) .wb-update{display:none!important}
.wb-update{background:#FEF3C7!important;color:#92400E!important;border:1px solid #F59E0B;border-radius:10px;font-weight:600;font-size:14px;
  width:calc(100% - 24px);margin:0 12px 12px;padding:8px 6px!important}   /* in the side bar */
.wb-update .q-icon.on-left{margin-right:6px;font-size:20px}
.wb-card{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:24px;width:100%;
  box-shadow:none!important}
.wb-card.q-card{box-shadow:none}
.wb-fold>.q-expansion-item__container>.q-item{margin:-8px -12px;padding:8px 12px;border-radius:10px}   /* a card whose title folds its contents */
.wb-fold>.q-expansion-item__container>.q-item>.q-item__section--side{padding-left:8px}
.wb-fold>.q-expansion-item__container>.q-expansion-item__content>.nicegui-expansion-content{padding:24px 0 0;gap:16px}
.wb-label{font-weight:700;font-size:14px;color:var(--text);margin-bottom:6px}
/* settings form: label | control | status chip */
.wb-frow{display:grid;grid-template-columns:180px minmax(0,1fr);column-gap:20px;align-items:start;width:100%;border-radius:10px}
.wb-frow.has-tag{grid-template-columns:180px minmax(0,1fr) 120px}
.wb-frow-label{min-height:42px;align-items:center;font-weight:700;font-size:14px;color:var(--text)}
.wb-frow-tag{min-height:42px;display:flex;align-items:center;justify-content:flex-end}
.wb-frow.wb-drop{background:var(--primary-soft);outline:2px dashed var(--primary);outline-offset:6px}
.wb-help{font-size:17px;color:var(--muted);cursor:help} .wb-tip{font-size:13px;line-height:1.6;max-width:420px}
.wb-box:empty{display:none}                                            /* no gap for an empty message area */
.wb-unset .q-field__native,.wb-unset .q-field__native span{color:var(--muted)}
.wb-inline-label{font-weight:700;font-size:14px;white-space:nowrap}
.wb-small.wb-error{color:var(--red)}
.wb-back{color:var(--primary);font-weight:700;cursor:pointer;font-size:15px}
.wb-pre{white-space:pre-wrap;word-break:break-word}
.wb-mono{font-family:Consolas,"Courier New",monospace;font-size:13px;background:var(--head);border-radius:8px;
  padding:10px 14px;white-space:pre-wrap;word-break:break-all}

/* side-by-side fields: a label that wraps to two lines must not push its box below the others' (user 2026-12-23) */
.wb-fields{display:grid;gap:16px 24px;align-items:end}
/* each field takes two rows of the grid (label / control), shared across the columns: the boxes line up whether or
   not a label wraps */
.wb-fields>.wb-field{display:grid;grid-row:span 2;grid-template-rows:subgrid;row-gap:4px;align-content:start}
.wb-fields>.wb-field>.wb-label-row{align-self:end}
.wb-label-row{display:flex;align-items:center;gap:6px;margin-bottom:6px} .wb-label-row .wb-label{margin-bottom:0}
/* parts of a card (wb.section) and an empty list */
.wb-section-title{font-weight:700;font-size:16px;color:var(--primary);border-left:3px solid var(--primary);
  padding-left:8px;line-height:1.2}       /* one step above the field labels (14px, dark) */
.wb-section-line{border-top:1px solid var(--line);padding-top:18px;margin-top:4px}
.wb-empty{width:100%;border:1px dashed var(--line);border-radius:10px;padding:18px 20px;color:var(--muted);
  font-size:14px;text-align:center;background:var(--bg)}
/* task page: 返回 and the task's buttons stay under the page header while the page scrolls; a long dialog keeps its
   title and 关闭 */
.wb-taskbar{position:sticky;top:68px;z-index:50;background:var(--bg);padding:12px 0;border-bottom:1px solid var(--line)}
.wb-dlg-head{position:sticky;top:0;z-index:50;background:#fff;box-shadow:0 -24px 0 #fff;   /* covers the card padding above */
  padding:12px 0;border-bottom:1px solid var(--line)}
.wb-branches{display:grid;grid-template-columns:max-content 1fr;gap:8px 20px;align-items:center;font-size:15px;
  color:var(--muted)}
.wb-branches .k{font-weight:700;color:var(--text)}
.wb-branch{font-family:Consolas,"Courier New",monospace;font-size:14px;color:var(--text);background:var(--head);
  border-radius:6px;padding:3px 10px;word-break:break-all}

/* buttons */
.q-btn{border-radius:8px;text-transform:none;min-height:42px;font-weight:700;font-size:15px;padding:0 20px}
.q-btn.wb-primary{background:var(--primary)!important;color:#fff!important}
.q-btn.wb-outline{background:#fff!important;color:var(--text)!important;border:1px solid var(--line)}
.q-btn.wb-danger{background:#fff!important;color:var(--red)!important;border:1px solid var(--line)}
.q-btn.wb-soft{background:var(--primary-soft)!important;color:var(--primary)!important}
.q-btn.wb-link{background:transparent!important;color:var(--primary)!important;min-height:0;padding:0 4px;max-width:100%}
.q-btn.wb-link .q-btn__content{white-space:normal;overflow-wrap:anywhere;text-align:left;justify-content:flex-start}
.q-btn.disabled,.q-btn[disabled]{opacity:.55!important}
.q-btn:before{box-shadow:none!important}

/* inputs: label above, plain outlined box */
.q-field--outlined .q-field__control{border-radius:8px;min-height:42px;background:#fff}
.q-field--outlined .q-field__control:before{border-color:var(--line)}
.q-field--outlined.q-field--readonly .q-field__control{background:#EEF2F8}
.q-field__native,.q-field__input{color:var(--text);font-size:15px}
.q-field--dense .q-field__control,.q-field--dense .q-field__marginal{min-height:42px;height:auto}
.wb-readonly{background:#EEF2F8;border-radius:8px;min-height:42px;display:flex;align-items:center;padding:0 16px;
  font-size:15px;width:100%}

/* tabs */
.wb-tabs .q-tab{text-transform:none;font-size:16px;color:var(--muted);padding:0 28px;min-height:52px;
  border-radius:10px 10px 0 0}
.wb-tabs .q-tab__label{font-size:16px}
.wb-tabs .q-tab--active{color:var(--primary);font-weight:700;background:var(--primary-soft)}
.wb-tabs .q-tab--active .q-tab__label{font-weight:700}
/* the value of a dense select sat low enough to cut off underscores ("01_ABC_APP" read "01 ABC APP"); the padding only
   on the outer box: on the inner span too it counted twice and a plain select stood 6px taller than an input beside it */
.q-select .q-field__native{line-height:1.6;padding-top:6px;padding-bottom:6px}
.q-select .q-field__native > span{line-height:1.6}
.wb-table th,.wb-nowrap{white-space:nowrap}
.wb-tabs .q-tab__indicator{height:3px;background:var(--primary)}
.wb-tabs{border-bottom:1px solid var(--line)}

/* chips */
.chip{display:inline-flex;align-items:center;border-radius:999px;padding:3px 14px;font-size:13px;font-weight:700;
  white-space:nowrap;line-height:20px}
.chip-blue{background:var(--blue-bg);color:var(--blue)} .chip-amber{background:var(--amber-bg);color:var(--amber)}
.chip-purple{background:var(--purple-bg);color:var(--purple)} .chip-red{background:var(--red-bg);color:var(--red)}
.chip-green{background:var(--green-bg);color:var(--green)} .chip-grey{background:var(--grey-bg);color:var(--grey)}

/* banners */
.wb-banner{border-radius:12px;padding:16px 24px;width:100%}
.wb-banner-amber{background:#FFF0D4;color:var(--amber)} .wb-banner-red{background:var(--red-bg);color:var(--red)}
.wb-banner-purple{background:var(--purple-bg);color:var(--purple)} .wb-banner-blue{background:var(--blue-bg);color:var(--blue)}
.wb-banner-green{background:var(--green-bg);color:var(--green)}     /* 测试通过 (验证板块) */
.wb-banner .wb-banner-title{font-weight:700;font-size:16px}
.wb-banner .q-btn{flex:none}
.wb-banner .q-btn .q-btn__content,.wb-actions .q-btn .q-btn__content{white-space:nowrap!important}
.wb-actions .q-btn{flex:none}
.q-btn.wb-remove{min-height:20px!important;padding:0!important;color:var(--muted);flex:none}
.q-btn.wb-remove:hover{color:var(--red)}                                         /* short actions next to a long path */

/* tables */
.wb-table{width:100%;border-collapse:collapse;font-size:15px}
.wb-table th{background:var(--head);color:var(--muted);font-weight:700;text-align:left;padding:14px 16px;font-size:15px}
.wb-table td{padding:16px;border-bottom:1px solid var(--line);vertical-align:middle}
.wb-table tr.clickable{cursor:pointer} .wb-table tr.clickable:hover td{background:#F8FAFE}
/* 模型设置: one row per stage; the same column widths in every table, so the selects stand below each other */
.wb-mset{table-layout:fixed} .wb-mset th:nth-child(1){width:19%} .wb-mset th:nth-child(2){width:25%} .wb-mset th:nth-child(3){width:32%}
.wb-mset th,.wb-mset td{padding-left:8px;padding-right:8px}
.wb-mset td,.wb-mset .q-field__native{font-size:14px}
.wb-mset-pick{display:flex;flex-wrap:wrap;gap:6px;width:100%} .wb-mset-pick>*{min-width:0}
.wb-mset-pick>:first-child{flex:3 1 181px} .wb-mset-pick>:last-child{flex:2 1 160px}
.wb-mset .q-field__control,.wb-mset-pick .q-field__control{padding:0 10px} .wb-mset .q-field__append,.wb-mset-pick .q-field__append{padding-left:4px;font-size:18px}
.wb-mset .q-select__dropdown-icon,.wb-mset-pick .q-select__dropdown-icon{font-size:18px}
.wb-table .id{color:var(--primary);font-weight:700;white-space:nowrap}
.q-table th{background:var(--head);color:var(--muted);font-weight:700;font-size:15px}
.q-table td{font-size:15px}
.q-table__card{box-shadow:none;border-radius:0}

/* stage bar */
.wb-stages{display:flex;align-items:flex-start;width:100%;padding:8px 8px 4px}
.wb-stage{flex:1;display:flex;flex-direction:column;align-items:center;position:relative;min-width:0}
.wb-stage .dot{width:28px;height:28px;border-radius:50%;border:2px solid var(--line);background:#fff;z-index:1;
  display:flex;align-items:center;justify-content:center;color:#fff;font-size:15px;font-weight:700}
.wb-stage.done .dot{background:var(--primary);border-color:var(--primary)}
.wb-stage.current .dot{border-color:var(--primary);box-shadow:inset 0 0 0 5px #fff;background:var(--primary)}
.wb-stage.current.tone-red .dot{border-color:var(--red);background:var(--red)}
.wb-stage.current.tone-purple .dot{border-color:var(--purple);background:var(--purple)}
.wb-stage.current.tone-amber .dot{border-color:#C47A00;background:#C47A00}
.wb-stage.skipped .dot{border-style:dashed}
.wb-stage:not(:last-child):after{content:"";position:absolute;top:14px;left:50%;width:100%;height:2px;background:var(--line)}
.wb-stage.done:not(:last-child):after{background:var(--primary)}
.wb-stage .name{margin-top:10px;font-size:16px;color:var(--muted);text-align:center}
.wb-stage.current .name{color:var(--primary);font-weight:700}
.wb-stage.current.tone-red .name{color:var(--red)} .wb-stage.current.tone-purple .name{color:var(--purple)}
.wb-stage .note{font-size:12px;color:var(--muted);text-align:center}

/* a list that can get long scrolls in its own box, the page stays short (user request 2026-12-30: 53 conflicts) */
.wb-scroll{width:100%;max-height:min(600px,65vh);overflow-y:auto;padding-right:12px;display:flex;flex-direction:column;gap:12px;
  /* a shadow at the edge behind which there is more: the white covers scroll with the content and hide it at the ends */
  background:linear-gradient(#fff 40%,transparent) top/100% 36px no-repeat local,linear-gradient(transparent,#fff 60%) bottom/100% 36px no-repeat local,
    linear-gradient(rgba(15,23,42,.16),transparent) top/100% 12px no-repeat scroll,linear-gradient(transparent,rgba(15,23,42,.16)) bottom/100% 12px no-repeat scroll}
.wb-scroll>*{flex-shrink:0}
.wb-scroll.lines{max-height:260px;gap:4px}

/* the document card of a task page: files, checks, remarks; each a bordered list of rows of one kind */
.wb-part{font-weight:700;font-size:15px;color:var(--muted);margin-top:8px;margin-bottom:-4px}
.wb-rows{border:1px solid var(--line);border-radius:12px;width:100%;overflow:hidden;container-type:inline-size}
@container (max-width:460px){.wb-docfile{flex-wrap:wrap} .wb-docfile .wb-file-text{flex:1 1 0} .wb-docfile .wb-item-acts{width:100%;padding-left:48px;justify-content:flex-start}}   /* two columns in a narrow window */
.wb-row{width:100%;border-bottom:1px solid var(--line)} .wb-row:last-child{border-bottom:0}
.wb-docfile{display:flex;align-items:center;gap:14px;padding:12px 18px}
.wb-docfile .wb-out-mark{width:34px;height:34px;border-radius:8px;font-size:12px} .wb-docfile .wb-file-dir{font-size:13px;margin-top:0}
.wb-check{display:grid;grid-template-columns:20px 176px minmax(0,1fr);gap:2px 12px;align-items:center;padding:11px 18px}
.wb-check>.q-icon{font-size:20px} .wb-check-green{color:#1E8E4E} .wb-check-red{color:var(--red)} .wb-check-grey{color:var(--muted)}
.wb-check-name{font-size:15px;color:var(--text)} .wb-check-text{font-size:14px;color:var(--muted);white-space:pre-line;overflow-wrap:anywhere}
.wb-check-text.bad{color:var(--red);font-weight:700}
.wb-check-detail{grid-column:2/-1;font-size:14px;line-height:1.7;color:var(--text);white-space:pre-wrap;overflow-wrap:anywhere;padding:4px 0 2px}
.wb-remarks>.q-expansion-item__container>.q-item{padding:10px 18px;min-height:46px;font-size:15px;color:var(--text)}
.wb-remarks.warn>.q-expansion-item__container>.q-item .q-item__label:before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;
  background:#E08A00;margin-right:10px;vertical-align:middle}
.wb-remarks .nicegui-expansion-content{padding:2px 18px 14px;gap:4px}
/* one point to confirm: what each side says, the names in one column */
.wb-point{border-top:1px solid var(--line);padding-top:14px;width:100%} .wb-point-title{font-weight:700;overflow-wrap:anywhere;margin-bottom:6px}
.wb-facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:12px 22px;width:100%;font-size:15px;line-height:1.6}
.wb-facts>.k{color:var(--muted);white-space:nowrap} .wb-facts>.v{color:var(--text);white-space:pre-wrap;overflow-wrap:anywhere}
.wb-facts.small{font-size:14px;gap:4px 16px}

/* timeline */
.wb-log{width:100%;max-height:420px;overflow-y:auto;border:1px solid var(--line);border-radius:10px;padding:12px 14px;
  font-size:13px;line-height:1.7;overflow-wrap:anywhere;color:var(--text);background:var(--bg)}
.wb-log-time{color:var(--muted)} .wb-log-bad{color:var(--red)} .wb-log-head{font-weight:700;color:var(--primary);margin:10px 0 2px} .wb-log>div:first-child>.wb-log-head:first-child{margin-top:0}
.wb-tl-item{position:relative;padding:0 0 18px 26px;border-left:2px solid var(--line);margin-left:6px}
.wb-tl-item:last-child{border-left-color:transparent}
.wb-tl-item:before{content:"";position:absolute;left:-7px;top:4px;width:12px;height:12px;border-radius:50%;background:var(--line)}
.wb-tl-item.first:before{background:var(--primary)}
.wb-tl-item .head{font-weight:700;font-size:15px} .wb-tl-item.first .head{color:var(--primary)}
.wb-tl-item .note{color:var(--muted);font-size:14px;white-space:pre-wrap;word-break:break-word}

/* bars */
.wb-bar{height:10px;border-radius:5px;background:#E9EEF6;width:100%;display:flex;overflow:hidden}
.wb-bar > span{height:100%;display:block}
.bar-blue{background:var(--primary)} .bar-brown{background:#8A4B00} .bar-purple{background:#6A3FA0}
.bar-red{background:#B42330} .bar-amber{background:#8A4B00}
.wb-legend{display:inline-flex;align-items:center;gap:6px;font-size:14px;color:var(--muted)}
.wb-legend i{width:12px;height:12px;border-radius:3px;display:inline-block}

/* drop zones */
.drop-zone .q-uploader__list{display:none} .drop-zone .q-uploader__subtitle{display:none}
.drop-zone{border:1px dashed #9DB4E8!important;background:#EAF0FE!important;border-radius:10px;box-shadow:none!important}
.drop-zone .q-uploader__header{background:transparent!important;color:var(--primary)!important}

/* kpi */
.wb-kpi .k{font-size:15px;font-weight:700;color:var(--muted)} .wb-kpi .v{font-size:34px;font-weight:700;margin:6px 0}
/* 数据统计: four numbers, then two tables side by side; below 1400 px the tables do not fit beside each other */
.wb-figures{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:24px;width:100%}
.wb-figure-cols{display:grid;grid-template-columns:1.3fr 1fr;gap:24px;width:100%;align-items:start}
@media (max-width: 1700px){.wb-kpi .v{font-size:28px;white-space:nowrap}}
@media (max-width: 1400px){.wb-figures{grid-template-columns:repeat(2,minmax(0,1fr))} .wb-figure-cols{grid-template-columns:minmax(0,1fr)}}

/* narrow screens: one column, menu instead of the nav */
@media (max-width: 900px){
  .wb-page{padding:16px 16px 32px}
  .wb-figure-cols .wb-table :is(th,td){padding:12px 6px;font-size:13px}
  .wb-header{padding:0 8px} .wb-nav>*{padding:0 10px;font-size:14px}
  .wb-menu-btn{display:inline-flex!important}
  .wb-cols{flex-direction:column!important} .wb-cols > *{width:100%!important;max-width:100%!important}
  .wb-grid-2,.wb-grid-4{grid-template-columns:1fr!important}
  .wb-title{font-size:24px}
  .wb-frow{grid-template-columns:minmax(0,1fr)!important} .wb-frow.has-tag{grid-template-columns:minmax(0,1fr) auto!important}
  .wb-frow.has-tag>.wb-frow-label{grid-column:1} .wb-frow.has-tag>.wb-frow-tag{grid-column:2;grid-row:1}
  .wb-frow.has-tag>:nth-child(2){grid-column:1 / -1;grid-row:2} .wb-frow-label{min-height:32px}
  .wb-stage .name{font-size:12px}
  .wb-hide-narrow{display:none!important}
}
.wb-grid-2{display:grid;grid-template-columns:1fr 1fr;gap:16px 24px;width:100%}
.wb-grid-4{display:grid;grid-template-columns:repeat(4,1fr);gap:16px 24px;width:100%}

/* ---- roomy pages (user request 2026-12-29: the pages read crowded): new tasks, task details, 项目信息. The task list and
   the statistics keep the dense look. What belongs together is close, parts are far apart; long explanations are behind
   ?; building blocks in web_layout.py */
.nicegui-content{overflow-x:clip}
.wb-loose{gap:28px;font-size:16px;line-height:1.6;counter-reset:wb-step}
.wb-loose.wb-form{max-width:1304px;padding-bottom:0}
.wb-loose .wb-card{padding:32px 36px}
.wb-loose .wb-card.gap-2{gap:14px} .wb-loose .wb-card.gap-3{gap:18px} .wb-loose .wb-card.gap-4{gap:24px}
.wb-loose .wb-card.gap-5{gap:28px}
.wb-loose .wb-label{font-size:15px} .wb-loose .wb-label-row{margin-bottom:8px;gap:8px}
.wb-loose .wb-small{font-size:14px} .wb-loose .wb-help{font-size:19px}
.wb-loose .wb-fields,.wb-loose .wb-grid-2,.wb-loose .wb-grid-4{gap:28px 40px}
.wb-loose .q-field--outlined .q-field__control{min-height:50px;border-radius:10px;padding:0 18px}
.wb-loose .q-field--dense .q-field__marginal{min-height:50px}
.wb-loose .q-field__native,.wb-loose .q-field__input{font-size:16px}
.wb-loose .q-textarea .q-field__native{padding-top:13px;padding-bottom:13px;min-height:96px}
.wb-loose .wb-readonly{min-height:50px;border-radius:10px;padding:8px 18px;font-size:16px;overflow-wrap:anywhere}
.wb-loose .wb-frow-label,.wb-loose .wb-frow-tag{min-height:50px} .wb-loose .wb-frow-label{font-size:15px}
.wb-loose .wb-frow{margin-bottom:4px}
.wb-loose .gap-5{gap:28px}                                             /* the two columns of a task page */
.wb-loose .wb-frow .q-btn.wb-outline,.wb-loose .wb-field .q-btn.wb-soft,.wb-loose .wb-field .q-btn.wb-outline{min-height:50px;border-radius:10px}
.wb-loose .wb-table td{padding:20px 16px} .wb-loose .wb-section-title{font-size:17px;color:var(--text)}
.wb-loose .wb-section{gap:20px} .wb-loose .wb-section-line{padding-top:28px;margin-top:8px}

/* a numbered card */
.wb-loose .wb-step.wb-card{gap:26px}
.wb-step-head{gap:14px;min-height:42px} .wb-step-title{font-size:20px;font-weight:700;line-height:1.3;white-space:nowrap}
.wb-steps{gap:28px}                                  /* the cards of a refreshable */
.wb-step-no{counter-increment:wb-step;width:30px;height:30px;border-radius:50%;background:var(--primary-soft);color:var(--primary);
  font-weight:700;font-size:15px;display:flex;align-items:center;justify-content:center;flex:none}
.wb-step-no:before{content:counter(wb-step)}
.wb-step-note{font-size:14px;color:var(--muted);min-width:0} .wb-step-note.wb-warn{color:#C2410C}
.wb-step-body{gap:28px} .wb-step-body:not(:has(>*)){display:none}

/* input items */
.wb-inputs{display:flex;flex-direction:column;gap:34px;width:100%} .wb-group{width:100%}
.wb-group-head{display:flex;align-items:center;gap:8px;width:100%;padding:0 0 14px;background:none;border:0;cursor:pointer;
  color:var(--text);font:inherit;text-align:left}
.wb-group-title{font-size:17px;font-weight:700} .wb-group-note{font-size:14px;color:var(--muted);margin-left:4px}
.wb-arrow{width:24px;flex:none;color:var(--muted);transition:transform .15s} .wb-group-head .wb-arrow{font-size:24px}
.q-btn.wb-arrow{min-height:24px!important;height:24px;padding:0!important}
.wb-arrow.open{transform:rotate(90deg)}
.wb-items{display:flex;flex-direction:column;gap:14px;width:100%}
.wb-item{border:1px solid var(--line);border-radius:12px;background:#fff;width:100%} .wb-item.todo{border-color:#E9B95C}
.wb-item-head{display:grid;grid-template-columns:24px 190px minmax(0,1fr) 122px minmax(140px,auto);column-gap:14px;align-items:center;
  min-height:70px;padding:12px 22px 12px 16px}
.wb-item-name{font-weight:700;display:flex;align-items:center;gap:6px;overflow-wrap:anywhere}
.wb-item-sum{color:var(--muted);font-size:15px;min-width:0;overflow-wrap:anywhere}
.wb-item-sum .chip{margin-top:8px}
.wb-not-listed{border-top:1px solid var(--line);padding:6px 22px 6px 54px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.wb-picked{border-top:1px solid var(--line);background:#FAFBFD;border-radius:0 0 12px 12px;padding:12px 22px 14px 54px;display:grid;
  grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:8px 14px;max-height:330px;overflow-y:auto}
.wb-picked-one{display:flex;align-items:center;gap:8px;background:#fff;border:1px solid var(--line);border-radius:8px;padding:6px 8px 6px 14px;min-width:0}
.wb-picked-one .q-btn{color:var(--muted)}
.wb-wipe{font-size:18px;color:var(--muted);cursor:pointer} .wb-wipe:hover{color:var(--text)}
.wb-item-acts{display:flex;gap:14px;justify-content:flex-end}
.wb-loose .wb-item .q-field--outlined .q-field__control{min-height:44px;padding:0 14px}
.wb-loose .wb-item .q-field--dense .q-field__marginal{min-height:44px} .wb-loose .wb-item .q-field__native{font-size:15px}
.wb-item-body{border-top:1px solid var(--line);padding:10px 22px 16px 54px}

/* a file on two lines */
.wb-file{display:flex;align-items:center;gap:14px;padding:14px 4px;border-bottom:1px solid var(--head);width:100%;text-align:left}
.wb-item-body>.wb-file:last-child,.wb-ask>.wb-file:last-child{border-bottom:0}
.wb-file-icon{color:#8FA0B8;font-size:22px;flex:none} .wb-file-text{flex:1;min-width:0}
.wb-file-name{font-size:15px;line-height:1.5;color:var(--text);overflow-wrap:anywhere}
.wb-file-dir{font-size:13.5px;line-height:1.5;color:var(--muted);margin-top:2px;display:flex;flex-wrap:wrap;gap:4px 10px;overflow-wrap:anywhere}
.wb-copies{background:var(--head);border-radius:5px;padding:0 8px;font-size:12.5px;cursor:help}
.wb-left-out{font-size:14px;color:var(--muted);display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:14px 4px 2px;
  border-top:1px solid var(--head)}

/* several versions of one document: a person chooses */
.wb-ask{background:#FFFAF0;border:1px solid #F3D9A4;border-radius:10px;padding:4px 18px;margin:10px 0}
.wb-ask-head{display:flex;align-items:center;gap:8px;color:var(--amber);font-weight:700;font-size:15px;padding:10px 0;
  border-bottom:1px solid #F6E6C6}
.wb-pick{background:none;border:0;border-bottom:1px solid #F6E6C6;cursor:pointer;font:inherit}
.wb-pick:hover .wb-pick-dot,.wb-pick:focus-visible .wb-pick-dot{color:var(--primary)} .wb-pick-dot{font-size:22px;color:var(--muted);flex:none}
.wb-pick:hover .wb-file-name{color:var(--primary)}

/* a tick box as a card */
.wb-tiles{display:grid;grid-template-columns:1fr 1fr;gap:20px 40px;width:100%}
.wb-tile{border:1px solid var(--line);border-radius:12px;padding:14px 18px;width:100%}
.wb-tile[aria-checked="true"]{border-color:var(--primary);background:#F5F8FF}
.wb-tile .q-checkbox__label{font-weight:700;padding-left:10px;line-height:1.5} .wb-tile-note{font-weight:400;font-size:14px;color:var(--muted)}

/* the files a task writes */
.wb-outs{display:flex;flex-direction:column;gap:14px;width:100%}
.wb-out{display:flex;align-items:center;gap:18px;border:1px solid var(--line);border-radius:12px;padding:16px 22px;width:100%}
.wb-out-mark{width:42px;height:42px;border-radius:9px;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:14px;
  flex:none;background:var(--grey-bg);color:var(--grey)}
.wb-out-mark.word{background:var(--blue-bg);color:var(--blue)} .wb-out-mark.excel{background:var(--green-bg);color:var(--green)}
.wb-out-mark.pdf{background:var(--red-bg);color:var(--red)}
.wb-code{font-family:Consolas,"Courier New",monospace;font-size:15px;background:var(--head);border-radius:8px;padding:8px 16px;overflow-wrap:anywhere}

/* what is left and the submit button, always in view; the white band runs across the page */
.wb-actionbar{position:sticky;bottom:0;z-index:40;width:100%;display:flex;justify-content:flex-end;align-items:center;gap:20px;padding:16px 0;margin-top:4px}
.wb-actionbar:before{content:"";position:absolute;top:0;bottom:0;left:-100vw;right:-100vw;background:#fff;border-top:1px solid var(--line);z-index:-1}
.wb-actionbar .wb-warn{font-size:15px} .wb-actionbar .q-btn{min-height:46px;padding:0 26px}
@media (max-width: 900px){
  .wb-loose{gap:18px} .wb-loose .wb-card{padding:20px 18px}
  .wb-loose .wb-fields,.wb-tiles{grid-template-columns:1fr!important} .wb-loose .wb-fields>.wb-field{grid-column:1/-1}
  .wb-step-head{flex-wrap:wrap} .wb-item-head{grid-template-columns:24px minmax(0,1fr) auto;row-gap:10px}
  .wb-check{grid-template-columns:20px minmax(0,1fr)} .wb-check-text{grid-column:2}
  .wb-docfile{flex-wrap:wrap} .wb-docfile .wb-item-acts{width:100%;padding-left:48px;justify-content:flex-start}
  .wb-item-sum,.wb-item-acts{grid-column:2/-1;grid-row:auto} .wb-item-state{grid-row:1;grid-column:3} .wb-item-acts{justify-content:flex-start}
  .wb-item-body{padding-left:18px} .wb-out{flex-wrap:wrap}
}
"""

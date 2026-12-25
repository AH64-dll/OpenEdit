mod aero;
use super::*;
use rune::{
    Color, Cursor, Cx, Drag, El, Icon, Phase, ScrollSpec, SurfaceFit, TextStyle, col, el, icon,
    row, text, text_input, tok::type_,
};

const BG: u32 = 0x0d1016;
const PANEL: u32 = 0x181c25;
const LINE: u32 = 0x303642;
const CONTROL: u32 = 0x252b37;
const INK: u32 = 0xf3f6fb;
const FAINT: u32 = 0xa4afc2;
const MINT: u32 = 0x68e8cf;
const LILAC: u32 = 0xb7acff;
const ALERT: u32 = 0xff9a84;
const STAGE: u32 = 0x090b10;

static ORCA: Icon = Icon {
    name: "orca-mark",
    view: 64.,
    body: r##"<path fill="currentColor" d="M3 38Q8 25 26 22Q32 11 44 8Q38 15 39 23Q48 26 53 26Q55 20 63 19Q61 25 57 28Q60 31 60 37Q54 36 51 31Q44 32 38 38Q31 46 18 46Q3 46 3 38Z"/><path fill="#101620" d="M5 40Q15 43 24 37Q31 32 40 33Q29 46 17 45Q8 45 5 40ZM16 32Q18 26 27 27Q23 33 16 32Z"/><path fill="currentColor" d="M22 41Q27 50 38 51Q31 45 31 38Z"/>"##,
};
static PLAY: Icon = Icon {
    name: "play",
    view: 24.,
    body: r#"<path fill="currentColor" d="M6 3L21 12L6 21Z"/>"#,
};
static PAUSE: Icon = Icon {
    name: "pause",
    view: 24.,
    body: r#"<path fill="currentColor" d="M5 4H10V20H5ZM14 4H19V20H14Z"/>"#,
};
static MEDIA: Icon = Icon {
    name: "media",
    view: 24.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="1.6" d="M3 4H21V20H3ZM3 9H21M7 4L10 9M14 4L17 9"/><path fill="currentColor" d="M10 11L15 14L10 17Z"/>"#,
};
static FOLDER: Icon = Icon {
    name: "folder",
    view: 24.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" d="M2 5H10L13 8H22V20H2ZM2 10H22"/>"#,
};
static PLUS: Icon = Icon {
    name: "plus",
    view: 24.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M5 12H19M12 5V19"/>"#,
};
static UP: Icon = Icon {
    name: "export",
    view: 24.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" d="M5 13V20H19V13M12 15V3M6 9L12 3L18 9"/>"#,
};
static CUT: Icon = Icon {
    name: "cut",
    view: 24.,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M8 8L20 20M8 16L20 4"/></g>"#,
};

fn c(rgb: u32) -> Color {
    Color::srgb(rgb)
}
fn label(msg: impl Into<String>, size: f32, weight: f32, tint: u32) -> El {
    text(msg.into())
        .font(TextStyle::new(size, weight))
        .color(c(tint))
}
fn title(msg: impl Into<String>) -> El {
    label(msg, 13., 600., INK)
}
fn hint(msg: impl Into<String>) -> El {
    label(msg, 12., 400., FAINT).wrap()
}
fn eyebrow(msg: impl Into<String>) -> El {
    text(msg.into())
        .font(type_::SECTION.tracking(1.))
        .color(c(FAINT))
}
fn divider() -> El {
    el().w_full().h(1.).fill(c(LINE))
}
fn space() -> El {
    el().grow(1.)
}
fn panel() -> El {
    col().radius(10.).clip_rounded(10.).fill(c(PANEL))
}
fn btn(
    key: &str,
    name: &str,
    art: Option<&'static Icon>,
    active: bool,
    enabled: bool,
    f: impl Fn(&mut Editor, &mut Tx) + 'static,
) -> El {
    let tint = if !enabled {
        0x788295
    } else if active {
        BG
    } else {
        INK
    };
    let mut b = row()
        .key(key.to_owned())
        .role("button")
        .label(name.to_owned())
        .radius(7.)
        .px(11.)
        .h(32.)
        .gap(6.)
        .center()
        .fill(c(if active && enabled {
            MINT
        } else if enabled {
            CONTROL
        } else {
            0x1e232c
        }));
    if let Some(g) = art {
        b = b.child(icon(g, 16.).color(c(tint)));
    }
    if !name.is_empty() {
        b = b.child(label(name, 12., 600., tint));
    }
    if enabled {
        b = b
            .cursor(Cursor::Pointer)
            .focusable(true)
            .hover_fill(c(if active { 0x9df5df } else { 0x3a4352 }))
            .on_press(f);
    }
    b
}
fn action(key: &'static str, name: &str, enabled: bool) -> El {
    btn(
        key,
        name,
        if key == "split" { Some(&CUT) } else { None },
        false,
        enabled,
        move |s, _| s.act(key),
    )
}
fn picker(key: &'static str, name: &str, art: &'static Icon, primary: bool) -> El {
    btn(key, name, Some(art), primary, true, move |s, tx| {
        dialog(s, tx, key)
    })
}
fn time(t: f64) -> String {
    let ms = (t * 1000.).round() as u64;
    format!("{:02}:{:02}.{:03}", ms / 60000, ms / 1000 % 60, ms % 1000)
}
fn status(s: &Editor) -> El {
    let mut bar = row()
        .h(34.)
        .px(12.)
        .gap(9.)
        .items_center()
        .child(
            el().size(6., 6.)
                .radius(3.)
                .fill(c(if s.error { ALERT } else { MINT })),
        )
        .child(
            label(&s.status, 12., 500., if s.error { ALERT } else { FAINT })
                .key("status")
                .role("status")
                .grow(1.)
                .truncate(),
        );
    if !s.rendering.is_empty() {
        bar = bar.child(action("cancel", "Cancel", true).h(26.));
    } else if !s.output.is_empty() {
        bar = bar.child(
            btn("reveal", "Show export", None, false, true, |s, tx| {
                if let Err(e) = tx.reveal_path(&s.output) {
                    s.fail(e.to_string())
                }
            })
            .h(26.),
        );
    }
    if !s.project.is_null() {
        bar = bar.child(label(
            format!("Revision {}", s.project["revision"]),
            11.,
            500.,
            FAINT,
        ));
    }
    bar
}
fn welcome(s: &Editor) -> El {
    let mut root = col().w_full().h_full().center().fill(c(BG));
    let hero = col()
        .center()
        .gap(6.)
        .child(icon(&ORCA, 108.).color(c(MINT)))
        .child(label("Orca Editor", 38., 600., INK))
        .child(label(
            "Local video editing with agent review",
            15.,
            400.,
            FAINT,
        ));
    let buttons = row()
        .gap(10.)
        .child(picker("new", "New project", &PLUS, true).h(44.).w(162.))
        .child(picker("open", "Open folder", &FOLDER, false).h(44.).w(162.));
    root = root
        .child(hero)
        .child(el().h(32.))
        .child(buttons)
        .child(el().h(24.))
        .child(aero::theme_picker(s))
        .child(el().h(34.));
    if !s.status.is_empty() {
        root = root.child(
            label(&s.status, 13., 500., if s.error { ALERT } else { FAINT })
                .max_w(500.)
                .wrap(),
        );
    }
    root.on_drop_files(|s: &mut Editor, files, _| {
        if let Some(path) = files.first() {
            s.send(json!({"action":"open","path":path}))
        }
    })
}
fn header(s: &Editor) -> El {
    row()
        .h(54.)
        .items_center()
        .gap(8.)
        .px(6.)
        .child(icon(&ORCA, 40.).color(c(MINT)))
        .child(label("Orca", 19., 600., INK))
        .child(el().w(14.))
        .child(picker("new", "New", &PLUS, false))
        .child(picker("open", "Open", &FOLDER, false))
        .child(el().w(10.))
        .child(title(string(&s.project["name"])).grow(1.).truncate())
        .child(aero::theme_picker(s))
        .child(action("refresh", "Refresh", true))
        .child(btn(
            "export-panel",
            "Export",
            Some(&UP),
            true,
            s.duration() > 0.,
            |s, _| s.panel = Panel::Export,
        ))
}
fn media(s: &Editor, w: f32) -> El {
    let assets = list(&s.project["assets"]);
    let mut items = col()
        .key("bin")
        .grow(1.)
        .gap(7.)
        .scroll(ScrollSpec::default());
    for a in assets {
        let id = a["id"].clone();
        let info = if a["kind"] == "image" {
            "Image   ·   5s still".into()
        } else {
            format!(
                "{}   ·   {}",
                string(&a["kind"]),
                time(number(&a["length"]))
            )
        };
        items = items.child(
            row()
                .key(format!("asset-{}", string(&id)))
                .h(58.)
                .radius(7.)
                .px(9.)
                .gap(9.)
                .items_center()
                .fill(c(CONTROL))
                .child(icon(&MEDIA, 20.).color(c(if a["kind"] == "audio" { MINT } else { LILAC })))
                .child(
                    col()
                        .grow(1.)
                        .gap(4.)
                        .child(title(string(&a["name"])).truncate_middle())
                        .child(label(info, 11., 400., FAINT).truncate()),
                )
                .child(icon(&PLUS, 17.).color(c(INK)))
                .role("button")
                .label(format!("Append {}", string(&a["name"])))
                .focusable(true)
                .cursor(Cursor::Pointer)
                .hover_fill(c(0x343e50))
                .on_press(move |s: &mut Editor| s.send(json!({"action":"append","id":id}))),
        );
    }
    if assets.is_empty() {
        items = items.child(
            col()
                .gap(10.)
                .center()
                .h(155.)
                .child(icon(&MEDIA, 30.).color(c(FAINT)))
                .child(hint("Drop media here")),
        );
    }
    panel()
        .w(w)
        .padding(14.)
        .gap(14.)
        .child(
            row()
                .items_center()
                .child(title("Media"))
                .child(space())
                .child(label(assets.len().to_string(), 12., 500., FAINT)),
        )
        .child(picker("import", "Import files", &PLUS, false).h(37.))
        .child(items)
        .child(hint("Click a file to append it to the timeline."))
}
fn stage(s: &Editor) -> El {
    let mut screen = col()
        .key("monitor")
        .grow(1.)
        .fill(c(STAGE))
        .clip_rounded(8.)
        .center()
        .gap(10.);
    if let Some(player) = &s.player {
        screen = screen
            .video(player, SurfaceFit::Fit)
            .on_press(|s: &mut Editor| s.toggle());
    } else {
        let msg = if !s.rendering.is_empty() {
            "Rendering…"
        } else if s.duration() > 0. {
            "Play to render this revision"
        } else if list(&s.project["assets"]).is_empty() {
            "Import media to begin"
        } else {
            "Click a file to add it to the timeline"
        };
        screen = screen
            .child(icon(&ORCA, 70.).color(c(0x485565)))
            .child(label(msg, 13., 500., FAINT));
        if s.duration() > 0. && s.rendering.is_empty() {
            screen = screen.child(btn(
                "make-preview",
                "Render preview",
                Some(&PLAY),
                true,
                true,
                |s, _| s.act("preview"),
            ));
        }
    }
    let bar = row()
        .h(42.)
        .items_center()
        .gap(6.)
        .child(
            text(time(s.cursor))
                .font(type_::MONO_CAPTION.mono())
                .color(c(MINT)),
        )
        .child(space())
        .child(btn(
            "prev",
            "−1f",
            None,
            false,
            s.duration() > 0.,
            |s, _| s.step(-1.),
        ))
        .child(
            btn(
                "play",
                "",
                Some(if s.playing { &PAUSE } else { &PLAY }),
                true,
                s.duration() > 0.,
                |s, _| s.toggle(),
            )
            .label(if s.playing { "Pause" } else { "Play" })
            .w(44.),
        )
        .child(btn(
            "next",
            "+1f",
            None,
            false,
            s.duration() > 0.,
            |s, _| s.step(1.),
        ))
        .child(space())
        .child(
            text(time(s.duration()))
                .font(type_::MONO_CAPTION.mono())
                .color(c(FAINT)),
        );
    panel()
        .grow(1.)
        .padding(10.)
        .gap(6.)
        .child(screen)
        .child(bar)
}
fn property(name: &str, value: impl Into<String>) -> El {
    row()
        .items_center()
        .gap(5.)
        .child(label(name, 12., 400., FAINT))
        .child(space())
        .child(label(value, 12., 500., INK).truncate())
}
fn inspector(s: &Editor) -> El {
    let content = col().gap(14.);
    let Some(clip) = s.clip() else {
        return content
            .child(eyebrow("SEQUENCE"))
            .child(property("Duration", time(s.duration())))
            .child(property(
                "Frame rate",
                format!("{:.3} fps", number(&s.project["fps"])),
            ))
            .child(property(
                "Tracks",
                list(&s.project["tracks"]).len().to_string(),
            ))
            .child(divider())
            .child(title("Clip inspector"))
            .child(hint(
                "Select a timeline clip to trim, mute or reposition it.",
            ))
            .child(divider())
            .child(eyebrow("SHORTCUTS"))
            .child(property("Play / pause", "Space"))
            .child(property("Step one frame", "←  →"))
            .child(property("Split", "S"))
            .child(property("Undo", "Ctrl Z"));
    };
    let editable = clip["locked"] != true;
    content
        .child(title(string(&clip["name"])).wrap())
        .child(property("Position", time(number(&clip["start"]))))
        .child(property("Source in", time(number(&clip["source"]))))
        .child(property("Duration", time(number(&clip["length"]))))
        .child(property("Effects", clip["effects"].to_string()))
        .child(divider())
        .child(eyebrow(if editable { "AT PLAYHEAD" } else { "LOCKED" }))
        .child(
            row()
                .gap(6.)
                .child(action("trim in", "Trim in", editable).grow(1.))
                .child(action("trim out", "Trim out", editable).grow(1.)),
        )
        .child(action("move", "Move start here", editable))
        .child(action(
            "mute",
            if clip["muted"] == true {
                "Unmute"
            } else {
                "Mute"
            },
            editable,
        ))
        .child(action("ripple", "Ripple delete", editable))
}
fn agent(s: &Editor) -> El {
    let mut body = col().gap(10.);
    if !s.proposal.is_null() {
        let id = s.proposal["proposal_id"].clone();
        let stale = s.proposal["base_revision"] != s.project["revision"];
        let changes = serde_json::to_string_pretty(
            &json!({"changes":s.proposal["changes"],"ops":s.proposal["ops"]}),
        )
        .unwrap();
        let other = id.clone();
        return body
            .child(btn("back", "All proposals", None, false, true, |s, _| {
                s.proposal = Value::Null
            }))
            .child(title(string(&s.proposal["label"])).wrap())
            .child(hint(if stale {
                "Stale revision. Ask for a new proposal."
            } else {
                "Review every operation before applying."
            }))
            .child(
                text(changes)
                    .font(TextStyle::new(11., 400.).mono().lh(16.))
                    .wrap()
                    .color(c(INK)),
            )
            .child(
                row()
                    .gap(6.)
                    .child(
                        btn("reject", "Reject", None, false, true, move |s, _| {
                            s.send(json!({"action":"reject","id":id}))
                        })
                        .grow(1.),
                    )
                    .child(
                        btn("approve", "Approve", None, true, !stale, move |s, _| {
                            s.send(json!({"action":"approve","id":other}))
                        })
                        .grow(1.),
                    ),
            );
    }
    body = body.child(eyebrow("REVIEW INBOX"));
    let inbox = list(&s.project["proposals"]);
    if inbox.is_empty() {
        body = body.child(hint("No proposals waiting."));
    }
    for p in inbox {
        let id = p["proposal_id"].clone();
        body = body.child(
            btn(
                &format!("review-{}", string(&id)),
                if p["stale"] == true {
                    "Stale proposal"
                } else {
                    "Review proposal"
                },
                None,
                false,
                true,
                move |s, _| s.send(json!({"action":"detail","id":id})),
            )
            .child(title(string(&p["label"])).truncate()),
        );
    }
    body=body.child(action("focus","Share playhead & selection",true)).child(divider())
        .child(eyebrow("CONNECT AN AGENT")).child(hint("Copy a project-bound MCP configuration. The agent can inspect and propose. You approve changes here."));
    for (key, name) in [
        ("codex", "Copy Codex TOML"),
        ("mcp", "Copy MCP JSON"),
        ("opencode", "Copy OpenCode JSON"),
    ] {
        body = body.child(btn(key, name, None, false, true, move |s, _| {
            s.send(json!({"action":"config","format":key}))
        }));
    }
    body
}
fn guidance(s: &Editor) -> El {
    let mut body = col().gap(9.).child(eyebrow("PROJECT REFERENCE"));
    for (key, name) in [
        ("none", "No skill"),
        ("edit-planning", "Plan an edit"),
        ("review-notes", "Review notes"),
        ("qc-standards", "Quality check"),
    ] {
        body = body.child(
            btn(key, name, None, s.skill == key, true, move |s, _| {
                s.skill = key.into()
            })
            .h(28.),
        );
    }
    body.child(eyebrow("SAVED NOTES"))
        .child(text_input(&s.memory,type_::BODY.lh(19.)).key("memory").label("Project guidance").return_inserts_newline(true)
            .h(100.).padding(9.).radius(6.).fill(c(BG)).color(c(INK)).on_edit(|s:&mut Editor|&mut s.memory))
        .child(hint("Shared with the project agent. Leave blank to clear notes. Keep credentials out."))
        .child(btn("save-guide","Save guidance",None,true,true,|s,_|s.send(json!({"action":"guidance","memory":s.memory.text,"skill":s.skill,"guidance_revision":s.guide_rev}))))
}
fn export(s: &Editor) -> El {
    col().gap(14.).child(title("Export video")).child(property("Container","MP4"))
        .child(property("Video","H.264  ·  CPU")).child(property("Audio","AAC  ·  48 kHz"))
        .child(property("Duration",time(s.duration())))
        .child(eyebrow("QUALITY"))
        .child(row().gap(6.).child(btn("standard","Standard",None,!s.high_quality,true,|s,_|s.high_quality=false).grow(1.))
            .child(btn("high","High",None,s.high_quality,true,|s,_|s.high_quality=true).grow(1.)))
        .child(hint("Uses project dimensions and frame rate. Orca checks the finished file and keeps earlier exports."))
        .child(picker("export","Choose destination",&UP,true))
}
fn sidebar(s: &Editor, w: f32) -> El {
    let n = list(&s.project["proposals"]).len();
    let tabs = row()
        .gap(4.)
        .child(
            btn(
                "inspector",
                "Clip",
                None,
                s.panel == Panel::Clip,
                true,
                |s, _| s.panel = Panel::Clip,
            )
            .grow(1.),
        )
        .child(
            btn(
                "agent",
                &if n == 0 {
                    "Agent".into()
                } else {
                    format!("Agent {n}")
                },
                None,
                s.panel == Panel::Agent,
                true,
                |s, _| s.panel = Panel::Agent,
            )
            .grow(1.),
        )
        .child(
            btn(
                "guide",
                "Guide",
                None,
                s.panel == Panel::Guide,
                true,
                |s, _| s.panel = Panel::Guide,
            )
            .grow(1.),
        );
    panel()
        .w(w)
        .padding(12.)
        .gap(12.)
        .child(tabs)
        .child(divider())
        .child(
            col()
                .key(format!(
                    "sidebar-{}",
                    match s.panel {
                        Panel::Agent if !s.proposal.is_null() => 4,
                        _ => s.panel as u8,
                    }
                ))
                .grow(1.)
                .scroll(ScrollSpec::default())
                .child(match s.panel {
                    Panel::Clip => inspector(s),
                    Panel::Agent => agent(s),
                    Panel::Guide => guidance(s),
                    Panel::Export => export(s),
                }),
        )
}

fn scrub(mut area: El, width: f32, start: f64, span: f64, id: Option<String>) -> El {
    if span <= 0. {
        return area;
    }
    area = area
        .cursor(Cursor::Pointer)
        .on_drag(move |s: &mut Editor, d: &mut Drag, tx| {
            if d.phase == Phase::Down {
                d.data = s.cursor as f32;
                if let Some(id) = &id {
                    s.selected = id.clone();
                    s.panel = Panel::Clip;
                }
            }
            let fps = number(&s.project["fps"]).max(1.);
            let t = start + f64::from((d.x / width).clamp(0., 1.)) * span;
            let t = if d.cancelled() {
                d.data.into()
            } else {
                (t * fps).round() / fps
            };
            s.seek(t, d.phase != Phase::Up);
            tx.instant();
        });
    area
}
fn timeline(s: &Editor, width: f32, height: f32) -> El {
    let editable = s.clip().is_some_and(|c| c["locked"] != true);
    let tools = row()
        .h(44.)
        .gap(7.)
        .items_center()
        .child(title("Timeline"))
        .child(el().w(10.))
        .child(action("undo", "Undo", s.project["undo"] == true))
        .child(action("redo", "Redo", s.project["redo"] == true))
        .child(el().w(1.).h(19.).fill(c(LINE)))
        .child(action("split", "Split", editable))
        .child(action("remove", "Remove", editable))
        .child(space())
        .child(label("Drag the ruler to seek", 11., 500., FAINT));
    let rail = 64.;
    let w = width - rail - 30.;
    let dur = s.duration();
    let range = if dur > 0. { dur } else { 30. };
    let x = |t: f64| w * (t / range) as f32;
    let mut ruler = el().key("ruler").size(w, 30.);
    let divisions = (w / 120.).max(2.) as usize;
    for i in 0..divisions * 5 {
        let f = i as f32 / (divisions * 5) as f32;
        let major = i % 5 == 0;
        let h = if major { 9. } else { 4. };
        ruler = ruler.child(el().size(1., h).absolute(w * f, 30. - h).fill(c(if major {
            FAINT
        } else {
            LINE
        })));
        if major {
            ruler = ruler.child(
                label(time(f64::from(f) * range), 10., 500., FAINT).absolute(w * f + 3., 5.),
            );
        }
    }
    let ruler = row().child(el().w(rail)).child(
        scrub(ruler, w, 0., dur, None).child(
            el().size(9., 9.)
                .radius(3.)
                .absolute(x(s.cursor) - 4., 19.)
                .fill(c(MINT)),
        ),
    );
    let mut lanes = col()
        .key("tracks")
        .grow(1.)
        .gap(4.)
        .scroll(ScrollSpec::default());
    let tracks = list(&s.project["tracks"]);
    let mut rows: Vec<_> = tracks.iter().collect();
    let empty_v = json!({"id":"V1","kind":"video"});
    let empty_a = json!({"id":"A1","kind":"audio"});
    if !rows.iter().any(|t| t["kind"] == "video") {
        rows.insert(0, &empty_v);
    }
    if !rows.iter().any(|t| t["kind"] == "audio") {
        rows.push(&empty_a);
    }
    for track in rows {
        let audio = track["kind"] == "audio";
        let mut lane = el().size(w, 46.).fill(c(0x11151d)).radius(5.);
        for clip in list(&track["clips"]) {
            let id = string(&clip["id"]);
            let start = number(&clip["start"]);
            let span = number(&clip["length"]);
            let size = (x(span) - 2.).max(2.);
            let selected = s.selected == id;
            let mut block = row()
                .key(format!("clip-{id}"))
                .size(size, 44.)
                .absolute(x(start), 1.)
                .radius(5.)
                .clip_rounded(5.)
                .items_center()
                .gap(6.)
                .fill(c(if clip["muted"] == true || clip["hidden"] == true {
                    LINE
                } else if audio {
                    0x20564f
                } else {
                    0x484780
                }))
                .border(
                    if selected { 2. } else { 1. },
                    c(if selected {
                        MINT
                    } else if audio {
                        0x34796c
                    } else {
                        0x6361aa
                    }),
                )
                .label(string(&clip["name"]).to_owned());
            if size > 32. {
                block = block
                    .px(10.)
                    .child(title(string(&clip["name"])).grow(1.).truncate());
            }
            if size > 170. {
                block = block.child(label(
                    time(span),
                    11.,
                    500.,
                    if audio { MINT } else { 0xd7d5ff },
                ));
            }
            lane = lane.child(scrub(block, size, start, span, Some(id.into())));
        }
        lane = lane.child(el().size(1.5, 46.).absolute(x(s.cursor), 0.).fill(c(MINT)));
        lanes = lanes.child(
            row()
                .items_center()
                .child(
                    label(
                        string(&track["id"]),
                        12.,
                        600.,
                        if audio { MINT } else { LILAC },
                    )
                    .w(rail - 6.)
                    .truncate(),
                )
                .child(el().w(6.))
                .child(lane),
        );
    }
    panel()
        .h(height)
        .px(14.)
        .gap(4.)
        .child(tools)
        .child(divider())
        .child(ruler)
        .child(lanes)
        .child(el().h(6.))
}
pub(super) fn view(s: &Editor, cx: &mut Cx<Editor>) -> El {
    if !s.minimal || s.full {
        return aero::view(s, cx);
    }
    if s.project.is_null() {
        return welcome(s);
    }
    let (width, height) = cx.window_size();
    let left = (width * 0.2).clamp(195., 325.);
    let right = (width * 0.225).clamp(250., 360.);
    let bottom = (height * 0.28).clamp(200., 330.);
    let center = if s.workspace == Workspace::Edit {
        stage(s)
    } else {
        aero::studio(s)
    };
    let workspace = row()
        .gap(8.)
        .grow(1.)
        .child(media(s, left))
        .child(center)
        .child(sidebar(s, right));
    col()
        .w_full()
        .h_full()
        .px(10.)
        .fill(c(BG))
        .child(header(s))
        .child(aero::minimal_tabs(s))
        .child(workspace)
        .child(el().h(8.))
        .child(timeline(s, width - 20., bottom))
        .child(status(s))
        .on_drop_files(|s: &mut Editor, files, _| s.send(json!({"action":"import","paths":files})))
}

//! Native interpretation of the shipped Iris desktop layout and colour tokens.
use super::*;
use std::f32::consts::PI;
const BASE: u32 = 0x1a1c20;
const FACE: u32 = 0x24272c;
const WELL: u32 = 0x131518;
const EDGE: u32 = 0x5c6c79;
const HAIR: u32 = 0x41464c;
const MUTED: u32 = 0xb2bac4;
const BLUE: u32 = 0xa1dbff;
const HEAD: u32 = 0xffd184;
const WHITE: u32 = 0xf2f4f6;
static LEFT: Icon = Icon {
    name: "left-panel",
    view: 20.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="1.5" d="M2 3H18V17H2ZM7 3V17"/>"#,
};
static RIGHT: Icon = Icon {
    name: "right-panel",
    view: 20.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="1.5" d="M2 3H18V17H2ZM13 3V17"/>"#,
};
static BACK: Icon = Icon {
    name: "previous",
    view: 20.,
    body: r#"<path fill="currentColor" d="M3 4H5V16H3ZM16 4L6 10L16 16Z"/>"#,
};
static NEXT: Icon = Icon {
    name: "next",
    view: 20.,
    body: r#"<path fill="currentColor" d="M15 4H17V16H15ZM4 4L14 10L4 16Z"/>"#,
};
static DOWN: Icon = Icon {
    name: "down",
    view: 20.,
    body: r#"<path fill="none" stroke="currentColor" stroke-width="2" d="M4 7L10 13L16 7"/>"#,
};
fn rail() -> El {
    row()
        .gradient(c(0x353b42), c(0x292d33))
        .items_center()
        .h(38.)
        .px(14.)
        .gap(8.)
}
fn caption(t: impl Into<String>) -> El {
    label(t, 12., 600., WHITE)
}
fn small(t: impl Into<String>) -> El {
    label(t, 11., 500., MUTED)
}
fn mono(t: impl Into<String>, color: u32) -> El {
    text(t.into())
        .font(TextStyle::new(11., 500.).mono())
        .color(c(color))
}
fn stamp(t: f64) -> String {
    let cs = (t * 100.).round() as u64;
    format!("{:02}:{:02}.{:02}", cs / 6000, cs / 100 % 60, cs % 100)
}
#[derive(PartialEq, Clone, Copy)]
enum Look {
    Glass,
    Blue,
    Active,
    Flat,
    Disabled,
}
use Look::*;
fn control(key: &str, name: &str, look: Look, f: impl Fn(&mut Editor, &mut Tx) + 'static) -> El {
    let mut b = row()
        .key(key.to_owned())
        .label(name.to_owned())
        .role("button")
        .h(26.)
        .px(9.)
        .gap(5.)
        .center()
        .radius(4.);
    b = match look {
        Glass | Blue => {
            let colors = if look == Blue {
                [0x528ab1, 0x457b9e, 0x326184, 0x345e7e]
            } else {
                [0x505b66, 0x424b55, 0x343c45, 0x393f47]
            };
            b.linear_gradient(
                PI,
                [
                    (0., c(colors[0])),
                    (0.47, c(colors[1])),
                    (0.51, c(colors[2])),
                    (1., c(colors[3])),
                ],
            )
            .border(1., c(if look == Blue { 0x79abcc } else { EDGE }))
        }
        Active => b.gradient(c(0x435f74), c(0x2e4d63)).border(1., c(0x718c9f)),
        _ => b,
    };
    if !name.is_empty() {
        b = b.child(label(
            name,
            12.,
            550.,
            if look == Disabled { 0x838b95 } else { WHITE },
        ));
    }
    if look != Disabled {
        b = b
            .cursor(Cursor::Pointer)
            .focusable(true)
            .hover_fill(c(0x47637a))
            .on_press(f);
    }
    b
}
pub(super) fn theme_picker(s: &Editor) -> El {
    let mut wrap = row()
        .h(29.)
        .items_center()
        .gap(1.)
        .px(2.)
        .fill(c(if s.minimal { CONTROL } else { 0x15232f }))
        .radius(if s.minimal { 7. } else { 5. })
        .border(1., c(if s.minimal { LINE } else { EDGE }));
    for (key, name, minimal) in [
        ("theme-aero", "Aero", false),
        ("theme-minimal", "Minimal", true),
    ] {
        let selected = minimal == s.minimal;
        let b = if s.minimal {
            btn(key, name, None, selected, true, move |s, _| {
                s.switch_theme(minimal)
            })
            .radius(5.)
        } else {
            control(
                key,
                name,
                if selected { Active } else { Flat },
                move |s, _| s.switch_theme(minimal),
            )
        };
        wrap = wrap.child(b.h(24.).px(9.));
    }
    wrap
}
fn topbar(s: &Editor, width: f32) -> El {
    let mut bar = row().h(50.).px(17.).items_center().gap(8.).linear_gradient(
        PI,
        [
            (0., c(0x536c80)),
            (0.07, c(0x425d72)),
            (0.48, c(0x354b5b)),
            (0.51, c(0x243545)),
            (0.92, c(0x233340)),
            (1., c(0x192836)),
        ],
    );
    if let Some(image) = &s.frame {
        bar = bar.child(
            el().size(width, 50.)
                .absolute(0., 0.)
                .pixels_fit(image.pixels(), SurfaceFit::Stretch),
        );
    }
    let logo = if let Some(image) = &s.logo {
        el().size(31., 31.)
            .pixels_fit(image.pixels(), SurfaceFit::Fit)
    } else {
        el().size(31., 31.)
            .gradient(c(0xb6f1fc), c(0x536182))
            .radius(8.)
            .center()
            .child(icon(&PLAY, 16.).color(c(BG)))
    };
    bar = bar
        .child(el().absolute(0., 0.).size(width, 1.).fill(c(0x9aadbd)))
        .child(logo)
        .child(
            row()
                .gap(4.)
                .items_center()
                .child(
                    text("Orca")
                        .font(TextStyle::new(20., 620.).tracking(-0.9))
                        .color(Color::WHITE),
                )
                .child(
                    text("Editor")
                        .font(TextStyle::new(20., 360.).tracking(-0.9))
                        .color(c(0xd8eafa)),
                ),
        )
        .child(el().w(10.))
        .child(el().size(1., 20.).fill(c(EDGE)))
        .child(el().w(8.))
        .child(small("Project"))
        .child(
            control("open", "", Flat, |s, tx| dialog(s, tx, "open"))
                .w((width * 0.19).min(240.))
                .h(29.)
                .label("Open project folder")
                .fill(c(0x172530))
                .border(1., c(0x879bab))
                .child(
                    label(
                        if s.project.is_null() {
                            "— select —"
                        } else {
                            string(&s.project["name"])
                        },
                        12.,
                        500.,
                        WHITE,
                    )
                    .grow(1.)
                    .truncate(),
                )
                .child(icon(&DOWN, 14.).color(c(WHITE))),
        )
        .child(control("new", "+ New", Flat, |s, tx| dialog(s, tx, "new")));
    if width > 1024. {
        bar = bar.child(
            small("Review · MCP")
                .px(8.)
                .py(4.)
                .radius(4.)
                .fill(c(0x1d3040))
                .border(1., c(EDGE)),
        );
    }
    bar.child(space())
        .child(theme_picker(s))
        .child(
            control(
                "export-panel",
                "Export",
                if s.duration() > 0. { Blue } else { Disabled },
                |s, _| {
                    s.help = false;
                    s.desk = true;
                    s.panel = Panel::Export
                },
            )
            .h(29.)
            .px(17.),
        )
        .child(control("help", "Help", Flat, |s, _| {
            s.help = !s.help;
            s.desk = s.help
        }))
}
fn tabs(s: &Editor) -> El {
    let group = row()
        .h(31.)
        .px(3.)
        .gap(1.)
        .items_center()
        .fill(c(WELL))
        .radius(5.)
        .border(1., c(HAIR));
    group
        .child(
            control(
                "workspace-edit",
                "Edit",
                if s.workspace == Workspace::Edit {
                    Active
                } else {
                    Flat
                },
                |s, _| s.choose_workspace(Workspace::Edit),
            )
            .px(13.),
        )
        .child(
            control(
                "workspace-graphics",
                "Graphics",
                if s.workspace == Workspace::Graphics {
                    Active
                } else {
                    Flat
                },
                |s, _| s.choose_workspace(Workspace::Graphics),
            )
            .px(13.),
        )
}
fn note_panel(s: &mut Editor) {
    s.desk = true;
    s.help = false;
    s.panel = Panel::Agent;
    s.proposal = Value::Null;
}
fn nav(s: &Editor) -> El {
    let n = list(&s.project["proposals"]).len();
    let mut bar = rail()
        .h(45.)
        .gap(9.)
        .px(15.)
        .child(tabs(s))
        .child(
            control(
                "media-toggle",
                "",
                if s.library_hidden { Flat } else { Active },
                |s, _| s.library_hidden = !s.library_hidden,
            )
            .label("Toggle media library")
            .child(icon(&LEFT, 15.).color(c(WHITE)))
            .child(caption("Media")),
        )
        .child(
            row()
                .child(control(
                    "undo",
                    "Undo",
                    if s.project["undo"] == true {
                        Flat
                    } else {
                        Disabled
                    },
                    |s, _| s.act("undo"),
                ))
                .child(control(
                    "redo",
                    "Redo",
                    if s.project["redo"] == true {
                        Flat
                    } else {
                        Disabled
                    },
                    |s, _| s.act("redo"),
                )),
        )
        .child(
            label(&s.status, 11., 500., if s.error { ALERT } else { MUTED })
                .grow(1.)
                .truncate()
                .key("status")
                .role("status"),
        );
    if !s.rendering.is_empty() {
        bar = bar.child(control("cancel", "Cancel", Glass, |s, _| s.act("cancel")));
    } else if !s.output.is_empty() {
        bar = bar.child(control("reveal", "Show export", Flat, |s, tx| {
            if let Err(e) = tx.reveal_path(&s.output) {
                s.fail(e.to_string());
            }
        }));
    }
    bar.child(control(
        "workspace-code",
        if s.workspace == Workspace::Code {
            "Code"
        } else {
            "More  ·  Code"
        },
        if s.workspace == Workspace::Code {
            Active
        } else {
            Flat
        },
        |s, _| s.choose_workspace(Workspace::Code),
    ))
    .child(
        control(
            "desk-toggle",
            "",
            if s.desk { Active } else { Glass },
            |s, _| {
                if s.desk {
                    s.desk = false;
                    s.help = false
                } else {
                    note_panel(s)
                }
            },
        )
        .label("Guide & review")
        .child(icon(&RIGHT, 15.).color(c(WHITE)))
        .child(caption(if n > 0 {
            format!("Guide & review  ({n})")
        } else {
            "Guide & review".into()
        })),
    )
}
pub(super) fn minimal_tabs(s: &Editor) -> El {
    let mut bar = row().h(40.).items_center().gap(6.);
    for (id, name, mode) in [
        ("workspace-edit", "Edit", Workspace::Edit),
        ("workspace-graphics", "Graphics", Workspace::Graphics),
        ("workspace-code", "Code", Workspace::Code),
    ] {
        bar = bar.child(
            btn(id, name, None, s.workspace == mode, true, move |s, _| {
                s.choose_workspace(mode)
            })
            .h(27.),
        );
    }
    bar
}
fn library(s: &Editor) -> El {
    let mut root = col().w(240.).fill(c(FACE)).child(
        rail()
            .child(caption("Media library"))
            .child(space())
            .child(control("close-media", "Close", Flat, |s, _| {
                s.library_hidden = true
            })),
    );
    let choices = [
        ("Media", Library::Media),
        ("Graphics layers", Library::Layers),
        ("Captions", Library::Captions),
        ("Edit history", Library::History),
    ];
    let name = choices.iter().find(|(_, v)| *v == s.library).unwrap().0;
    let mut menu = col().padding(10.).gap(3.).child(
        control("library-view", "", Flat, |s, _| {
            s.library_menu = !s.library_menu
        })
        .h(30.)
        .fill(c(0x191e23))
        .border(1., c(EDGE))
        .label("Media library view")
        .child(caption(name))
        .child(space())
        .child(icon(&DOWN, 14.).color(c(WHITE))),
    );
    if s.library_menu {
        for (name, v) in choices {
            menu = menu.child(control(
                &format!("library-{name}"),
                name,
                if s.library == v { Active } else { Flat },
                move |s, _| {
                    s.library_menu = false;
                    s.library = v;
                    if !s.project.is_null()
                        && matches!(v, Library::Layers | Library::Captions)
                        && s.studio.is_null()
                    {
                        s.act("studio_read");
                    }
                },
            ));
        }
    }
    root = root.child(menu);
    let mut body = col()
        .key(format!("library-items-{}", s.library as u8))
        .grow(1.)
        .px(12.)
        .gap(9.)
        .scroll(ScrollSpec::default());
    match s.library {
        Library::Media => {
            let assets = list(&s.project["assets"]);
            if assets.is_empty() {
                body = body.child(
                    col()
                        .center()
                        .gap(5.)
                        .h(98.)
                        .child(small("No assets yet."))
                        .child(small(if s.project.is_null() {
                            "Create or open a project."
                        } else {
                            "Import media below."
                        })),
                );
            }
            for a in assets {
                let id = a["id"].clone();
                body = body
                    .child(
                        row()
                            .h(48.)
                            .gap(9.)
                            .items_center()
                            .cursor(Cursor::Pointer)
                            .hover_fill(c(0x343941))
                            .key(format!("asset-{}", string(&id)))
                            .role("button")
                            .focusable(true)
                            .label(format!("Append {}", string(&a["name"])))
                            .child(
                                rail()
                                    .px(0.)
                                    .size(34., 34.)
                                    .center()
                                    .radius(3.)
                                    .border(1., c(HAIR))
                                    .child(icon(&MEDIA, 19.).color(c(BLUE))),
                            )
                            .child(
                                col()
                                    .grow(1.)
                                    .gap(4.)
                                    .child(caption(string(&a["name"])).truncate_middle())
                                    .child(small(if a["kind"] == "image" {
                                        "image  ·  5s still".into()
                                    } else {
                                        format!(
                                            "{}  ·  {}",
                                            string(&a["kind"]),
                                            stamp(number(&a["length"]))
                                        )
                                    })),
                            )
                            .child(icon(&PLUS, 16.).color(c(BLUE)))
                            .on_press(move |s: &mut Editor| {
                                s.send(json!({"action":"append","id":id}))
                            }),
                    )
                    .child(divider());
            }
            body = body.child(
                control("import", "", Flat, |s, tx| {
                    dialog(s, tx, if s.project.is_null() { "new" } else { "import" })
                })
                .label(if s.project.is_null() {
                    "Create project"
                } else {
                    "Import media"
                })
                .h(66.)
                .gap(10.)
                .fill(c(BASE))
                .border(1., c(EDGE))
                .child(icon(&FOLDER, 28.).color(c(BLUE)))
                .child(
                    col()
                        .gap(4.)
                        .child(caption(if s.project.is_null() {
                            "Create project"
                        } else {
                            "Import media"
                        }))
                        .child(small(if s.project.is_null() {
                            "Choose a new folder"
                        } else {
                            "Drop files here or browse"
                        })),
                ),
            );
        }
        Library::History => {
            if list(&s.project["history"]).is_empty() {
                body = body.child(hint("Your edits will appear here."));
            }
            for item in list(&s.project["history"]).iter().rev() {
                body = body
                    .child(caption(string(&item["label"])).wrap())
                    .child(small(format!(
                        "{}  ·  {}",
                        string(&item["author"]),
                        string(&item["state"])
                    )))
                    .child(divider());
            }
        }
        v => {
            let kind = if v == Library::Layers {
                "layer"
            } else {
                "caption"
            };
            let entries = list(
                &s.studio[if v == Library::Layers {
                    "layers"
                } else {
                    "captions"
                }],
            );
            if entries.is_empty() {
                body = body.child(hint(if v == Library::Layers {
                    "No graphic yet"
                } else {
                    "No captions yet"
                }));
            }
            if !s.project.is_null() {
                body = body.child(control("open-graphics", "Open Graphics", Glass, |s, _| {
                    s.choose_workspace(Workspace::Graphics)
                }));
            }
            for entry in entries {
                let id = entry["id"].clone();
                let name = if v == Library::Layers {
                    string(&entry["name"])
                } else {
                    string(&entry["text"])
                };
                body=body.child(row().items_center().child(caption(name).grow(1.).truncate())
                    .child(control(&format!("remove-{id}"),"Delete",if entry["locked"]==true{Disabled}else{Flat},move|s,_|{
                        s.send(json!({"action":"studio_delete","kind":kind,"id":id,"revision":s.studio["revision"]}));
                    })));
            }
        }
    }
    root.child(body)
}
fn transport(s: &Editor, width: f32) -> El {
    let active = if s.duration() > 0. { Glass } else { Disabled };
    let volume = width > 650.;
    let w = (width - if volume { 550. } else { 365. }).max(28.);
    let frac = if s.duration() > 0. {
        (s.cursor / s.duration()) as f32
    } else {
        0.
    };
    let slider = |w: f32, v: f32| {
        el().size(w, 18.)
            .child(el().absolute(0., 7.).size(w, 4.).radius(2.).fill(c(EDGE)))
            .child(
                el().absolute(0., 7.)
                    .size(v * w, 4.)
                    .radius(2.)
                    .fill(c(0x83b5d2)),
            )
            .child(
                el().absolute(v * (w - 10.), 4.)
                    .size(10., 10.)
                    .radius(5.)
                    .fill(c(0x9ad4f3)),
            )
    };
    let mut bar = rail()
        .h(48.)
        .px(13.)
        .gap(7.)
        .child(
            control("prev", "", active, |s, _| s.step(-1.))
                .label("Previous frame")
                .w(29.)
                .px(0.)
                .child(icon(&BACK, 16.).color(c(WHITE))),
        )
        .child(
            control("play", "", Blue, |s, _| s.toggle())
                .label("Play / pause")
                .w(29.)
                .px(0.)
                .child(icon(if s.playing { &PAUSE } else { &PLAY }, 16.).color(c(WHITE))),
        )
        .child(
            control("next", "", active, |s, _| s.step(1.))
                .label("Next frame")
                .w(29.)
                .px(0.)
                .child(icon(&NEXT, 16.).color(c(WHITE))),
        )
        .child(mono(stamp(s.cursor), WHITE))
        .child(mono(
            if s.duration() > 0. {
                format!("/ {}", stamp(s.duration()))
            } else {
                "/ —".into()
            },
            MUTED,
        ))
        .child(space())
        .child(scrub(
            slider(w, frac).key("seek"),
            w,
            0.,
            s.duration(),
            None,
        ))
        .child(space());
    if volume {
        bar = bar.child(small("Volume")).child(
            slider(94., s.volume).key("volume").label("Volume").on_drag(
                |s: &mut Editor, d: &mut Drag, _| {
                    s.volume = (d.x / 94.).clamp(0., 1.);
                    if let Some(p) = &s.player {
                        p.set_volume(s.volume);
                    }
                },
            ),
        );
    }
    bar.child(control(
        "fullscreen",
        if s.full {
            "Exit full screen"
        } else {
            "Full screen"
        },
        Flat,
        |s, tx| {
            s.full = !s.full;
            tx.set_full_screen(s.full);
        },
    ))
}
fn monitor(s: &Editor, width: f32) -> El {
    let empty = s.project.is_null();
    let no_media = list(&s.project["assets"]).is_empty();
    let status = if empty {
        "Select a project"
    } else if !s.rendering.is_empty() {
        "Rendering…"
    } else if s.player.is_some() {
        "Up to date"
    } else if s.duration() > 0. {
        "Preview needed"
    } else {
        "No clips yet"
    };
    let mut screen = col()
        .key("monitor")
        .grow(1.)
        .center()
        .gap(7.)
        .fill(c(0x0b1118))
        .border(1., c(0x353940));
    if let Some(p) = &s.player {
        screen = screen
            .fill(c(0x0b0c0e))
            .video(p, SurfaceFit::Fit)
            .on_press(|s: &mut Editor| s.toggle());
    } else {
        let (msg, lines, button) = if empty {
            (
                "Start an edit",
                [
                    "Create a project or choose one above",
                    "to open its timeline.",
                ],
                "Create project",
            )
        } else if !s.rendering.is_empty() {
            ("Rendering…", ["The timeline is being processed.", ""], "")
        } else if s.duration() > 0. {
            (
                "Preview timeline",
                ["Play the current revision in the monitor.", ""],
                "Render preview",
            )
        } else if no_media {
            (
                "Bring in your first clip",
                [
                    "Import video, audio, or images. Add them",
                    "from the library to build your timeline.",
                ],
                "Import media",
            )
        } else {
            (
                "Choose a clip",
                [
                    "Click a file in the media library",
                    "to append it to your timeline.",
                ],
                "",
            )
        };
        screen = screen
            .child(
                text("PROGRAM MONITOR")
                    .font(TextStyle::new(10., 550.).mono().tracking(1.))
                    .color(c(MUTED)),
            )
            .child(label(msg, 25., 650., WHITE));
        let mut info = col().items_center().gap(3.);
        for line in lines {
            if !line.is_empty() {
                info = info.child(label(line, 12., 400., MUTED));
            }
        }
        screen = screen.child(info);
        if !button.is_empty() {
            screen = screen.child(el().h(3.)).child(
                control("monitor-action", button, Glass, |s, tx| {
                    if s.project.is_null() {
                        dialog(s, tx, "new");
                    } else if s.duration() > 0. {
                        s.act("preview")
                    } else {
                        dialog(s, tx, "import")
                    }
                })
                .h(31.)
                .px(14.),
            );
        }
    }
    let mut pane = col().grow(1.);
    if !s.full {
        pane = pane.child(
            rail()
                .child(caption("Program monitor"))
                .child(space())
                .child(small(if s.player.is_some() {
                    "Preview"
                } else {
                    "Source"
                }))
                .child(small(status).px(6.).py(3.).radius(3.).fill(c(WELL))),
        );
    }
    pane.child(col().grow(1.).padding(9.).fill(c(0x101114)).child(screen))
        .child(transport(s, width))
}
pub(super) fn studio(s: &Editor) -> El {
    let code = s.workspace == Workspace::Code;
    let is_project = !s.project.is_null();
    let mut header = rail()
        .child(caption(if code { "Project source" } else { "Graphics" }))
        .child(space());
    if is_project {
        header = header.child(control("studio_read", "Reload source", Flat, |s, _| {
            s.act("studio_read")
        }));
        if code {
            header=header.child(control("apply-source","Apply source",if s.studio["worker_ready"]==true{Blue}else{Disabled},|s,_|{
                s.send(json!({"action":"studio_apply","source":s.source.text,"revision":s.studio["revision"]}));
            }));
        } else {
            header = header.child(control(
                "graphics-preview",
                "Render preview",
                if s.duration() > 0. { Blue } else { Disabled },
                |s, _| {
                    s.workspace = Workspace::Edit;
                    s.act("preview");
                },
            ));
        }
    }
    let mut pane = col()
        .grow(1.)
        .fill(c(if s.minimal { PANEL } else { BASE }))
        .child(header);
    if !is_project {
        return pane.child(
            col()
                .grow(1.)
                .center()
                .gap(12.)
                .child(hint("Select a project to edit."))
                .child(control("studio-new", "Create project", Glass, |s, tx| {
                    dialog(s, tx, "new")
                })),
        );
    }
    if code {
        if s.studio["worker_ready"] == false {
            pane = pane.child(
                hint("Install the optional authoring worker to apply project source.").padding(9.),
            );
        }
        if !s.studio.is_null() && s.studio["revision"] != s.project["revision"] {
            pane = pane.child(
                hint("This source is from an older revision. Copy your draft before reloading.")
                    .padding(9.),
            );
        }
        return pane.child(
            text_input(&s.source, TextStyle::new(13., 400.).mono().lh(19.))
                .key("jsx")
                .grow(1.)
                .padding(14.)
                .color(c(WHITE))
                .fill(c(WELL))
                .return_inserts_newline(true)
                .on_edit(|s: &mut Editor| &mut s.source),
        );
    }
    let ready = if s.studio["graphics_ready"] == true {
        Glass
    } else {
        Disabled
    };
    let mut body = col()
        .key("graphics-body")
        .scroll(ScrollSpec::default())
        .grow(1.)
        .gap(12.)
        .padding(15.)
        .child(title("Composition"))
        .child(hint("Enter text for a layer or caption at the playhead."))
        .child(
            text_input(&s.draft, type_::BODY)
                .single_line()
                .key("draft")
                .label("Layer or caption text")
                .h(34.)
                .px(10.)
                .radius(4.)
                .fill(c(WELL))
                .color(c(INK))
                .border(1., c(EDGE))
                .on_edit(|s: &mut Editor| &mut s.draft),
        )
        .child(
            row()
                .gap(6.)
                .child(control("add-text", "+ Text", ready, |s, _| {
                    s.send(json!({"action":"studio_text","time":s.cursor,"text":s.draft.text}))
                }))
                .child(control("add-shape", "+ Shape", ready, |s, _| {
                    s.act("studio_shape")
                }))
                .child(control("add-caption", "+ Caption", Glass, |s, _| {
                    s.send(json!({"action":"studio_caption","time":s.cursor,"text":s.draft.text}))
                })),
        );
    if ready == Disabled {
        body = body.child(hint(
            "Text and shape layers are not installed. To add them, close Orca, run Orca Editor Setup again and tick \"Text and shape layers\". Captions work without them.",
        ));
    }
    for (title, kind, items) in [
        ("Graphics layers", "layer", "layers"),
        ("Captions", "caption", "captions"),
    ] {
        body = body.child(divider()).child(caption(title));
        for item in list(&s.studio[items]) {
            let id = item["id"].clone();
            let msg = if kind == "layer" {
                string(&item["name"]).to_string()
            } else {
                format!(
                    "{}    {}",
                    stamp(number(&item["start_sec"])),
                    string(&item["text"])
                )
            };
            body=body.child(row().gap(6.).items_center().child(label(msg,12.,400.,WHITE).truncate().grow(1.))
                .child(control(&format!("delete-{kind}-{id}"),"Delete",if item["locked"]==true{Disabled}else{Glass},
                              move|s,_|s.send(json!({"action":"studio_delete","id":id,"kind":kind,"revision":s.studio["revision"]})))));
        }
    }
    pane.child(body)
}
fn desk(s: &Editor) -> El {
    let mut root = col().w(280.).fill(c(FACE)).child(
        rail()
            .child(caption(if s.help { "Help" } else { "Editing desk" }))
            .child(space())
            .child(control("close-desk", "Close", Flat, |s, _| {
                s.desk = false;
                s.help = false
            })),
    );
    if s.help {
        return root.child(col().gap(14.).padding(14.).scroll(ScrollSpec::default()).grow(1.)
            .child(title("Orca Editor")).child(hint("Choose + New to create a folder. Use the project selector to reopen one. Changes are saved automatically."))
            .child(hint("Import media, then click a file to append it. Click inside a clip and press S to split. Click Guide & review for instructions and approvals."))
            .child(property("Open / New","Ctrl+O / Ctrl+N")).child(property("Import","Ctrl I")).child(property("Play / pause","Space"))
            .child(property("Step one frame","←  →")).child(property("Undo / Redo","Ctrl+Z / Ctrl+Y"))
            .child(property("Remove clip","Delete")).child(divider()).child(hint("The optional graphics engine runs separately. Both themes use the same native editor.")));
    }
    if s.project.is_null() {
        return root.child(hint("Select or create a project to start.").padding(15.));
    }
    let tabs = row()
        .px(10.)
        .h(46.)
        .items_center()
        .gap(3.)
        .child(
            control(
                "agent",
                "Guide & review",
                if s.panel == Panel::Agent {
                    Active
                } else {
                    Flat
                },
                |s, _| note_panel(s),
            )
            .grow(1.),
        )
        .child(
            control(
                "inspector",
                "Inspector",
                if s.panel == Panel::Clip { Active } else { Flat },
                |s, _| s.panel = Panel::Clip,
            )
            .grow(1.),
        );
    root = root.child(tabs);
    let mut inner = col()
        .key(format!("desk-{}-{}", s.panel as u8, s.proposal.is_null()))
        .grow(1.)
        .scroll(ScrollSpec::default())
        .padding(13.)
        .gap(11.);
    match s.panel {
        Panel::Export => inner = inner.child(export(s)),
        Panel::Clip => {
            inner = inner.child(inspector(s)).child(action(
                "remove",
                "Remove clip",
                s.clip().is_some_and(|v| v["locked"] != true),
            ))
        }
        Panel::Guide => inner = inner.child(guidance(s)),
        Panel::Agent => {
            if s.proposal.is_null() {
                inner=inner.child(label("Guide the edit",19.,620.,WHITE))
                    .child(hint("Pick a clip or move the playhead, then leave an instruction for your agent."))
                    .child(caption(format!("Edit instruction   ·   {}",stamp(s.cursor))))
                    .child(text_input(&s.note,type_::BODY.lh(18.)).key("instruction").label("Edit instruction").h(80.).padding(9.)
                        .return_inserts_newline(true).radius(3.).border(1.,c(EDGE)).color(c(WHITE)).fill(c(0x191e23)).on_edit(|s:&mut Editor|&mut s.note))
                    .child(control("save-note","Save instruction",Blue,|s,_|s.send(json!({"action":"note","time":s.cursor,"text":s.note.text}))))
                    .child(control("guide","Skills & project memory",Glass,|s,_|s.panel=Panel::Guide))
                    .child(divider());
            }
            inner = inner.child(agent(s));
        }
    }
    root.child(inner)
}
fn timeline(s: &Editor, width: f32) -> El {
    let editable = s.clip().is_some_and(|clip| clip["locked"] != true);
    let header = rail()
        .gap(4.)
        .child(caption("Timeline"))
        .child(space())
        .child(mono(stamp(s.cursor), HEAD))
        .child(
            small(if s.duration() > 0. {
                format!("/ {}", stamp(s.duration()))
            } else {
                "—".into()
            })
            .px(5.),
        )
        .child(control(
            "split",
            "Split   S",
            if editable { Glass } else { Disabled },
            |s, _| s.act("split"),
        ))
        .child(control(
            "note",
            "Mark for AI",
            if !s.project.is_null() {
                Glass
            } else {
                Disabled
            },
            |s, tx| {
                note_panel(s);
                tx.focus("instruction", true);
            },
        ))
        .child(control("zoom-in", "+", Glass, |s, _| {
            s.zoom = (s.zoom * 2.).min(64.)
        }))
        .child(control("zoom-out", "−", Glass, |s, _| {
            s.zoom = (s.zoom / 2.).max(1.)
        }))
        .child(control("fit", "Fit", Glass, |s, _| s.zoom = 1.));
    let mut root = col()
        .h(190.)
        .fill(c(WELL))
        .child(el().h(1.).fill(c(EDGE)))
        .child(header);
    let rail_width = 152.;
    let w = width - rail_width;
    let scale = s.zoom.max(1.);
    let dur = s.duration();
    let span = if dur > 0. {
        dur / f64::from(scale)
    } else {
        30.
    };
    let offset = if scale <= 1. {
        0.
    } else {
        (s.cursor - span / 2.).clamp(0., (dur - span).max(0.))
    };
    let x = |t: f64| w * ((t - offset) / span) as f32;
    let ticks = (w / 100.) as usize;
    let mut ruler = el().size(w, 24.).fill(c(0x25282e));
    for idx in 0..ticks * 5 {
        let pos = idx as f32 / (ticks * 5) as f32;
        let major = idx % 5 == 0;
        let h = if major { 10. } else { 4. };
        ruler = ruler.child(el().size(1., h).absolute(w * pos, 24. - h).fill(c(EDGE)));
        if major {
            ruler = ruler.child(
                label(stamp(offset + span * f64::from(pos)), 10., 400., MUTED)
                    .absolute(w * pos + 4., 3.),
            );
        }
    }
    let pointer = x(s.cursor);
    ruler = ruler.child(
        el().size(9., 10.)
            .radius(2.)
            .absolute(pointer - 4., 14.)
            .fill(c(HEAD)),
    );
    let mut keys = row()
        .w(rail_width)
        .h(24.)
        .items_center()
        .fill(c(0x25282e))
        .px(8.);
    if s.duration() > 0. {
        keys = keys
            .child(small("Tracks"))
            .child(space())
            .child(small(format!("{scale:.0}×")));
    }
    root = root.child(row().child(keys).child(scrub(
        ruler,
        w,
        offset,
        if dur > 0. { span } else { 0. },
        None,
    )));
    let mut lanes = col().key("tracks").grow(1.).scroll(ScrollSpec::default());
    let tracks = list(&s.project["tracks"]);
    if tracks.is_empty() {
        lanes = lanes.child(
            row()
                .h(94.)
                .child(el().w(rail_width).fill(c(0x25282e)))
                .child(col().grow(1.).center().child(hint(if s.project.is_null() {
                    "Create or open a project to start editing."
                } else {
                    "Click a file in the media library to add it here."
                }))),
        );
    }
    for (i, track) in tracks.iter().enumerate() {
        let audio = track["kind"] == "audio";
        let key = row()
            .size(rail_width, 40.)
            .px(12.)
            .gap(8.)
            .items_center()
            .fill(c(0x25282e))
            .border(0.5, c(HAIR))
            .child(
                small(if audio { "A" } else { "V" })
                    .px(5.)
                    .py(2.)
                    .radius(3.)
                    .fill(c(if audio { 0x30554c } else { 0x34556c })),
            )
            .child(caption(string(&track["id"])).grow(1.).truncate());
        let mut lane = el()
            .size(w, 40.)
            .fill(c(if i % 2 == 0 { BASE } else { WELL }));
        for clip in list(&track["clips"]) {
            let id = string(&clip["id"]);
            let start = number(&clip["start"]);
            let end = (start + number(&clip["length"])).min(offset + span);
            let begin = start.max(offset);
            if end <= begin {
                continue;
            }
            let len = (x(end) - x(begin) - 1.).max(1.);
            let mut block = col()
                .key(format!("clip-{id}"))
                .size(len, 34.)
                .absolute(x(begin), 3.)
                .clip_rounded(2.)
                .radius(2.)
                .fill(c(if clip["muted"] == true {
                    HAIR
                } else if audio {
                    0x30554c
                } else {
                    0x34556c
                }))
                .border(
                    1.,
                    c(if s.selected == id {
                        0xd0eeff
                    } else if audio {
                        0x618779
                    } else {
                        0x63879d
                    }),
                )
                .label(string(&clip["name"]).to_owned());
            if len > 16. {
                block = block
                    .px(5.)
                    .child(space())
                    .child(
                        label(string(&clip["name"]), 11., 550., WHITE)
                            .truncate()
                            .self_start()
                            .max_w_full()
                            .px(3.)
                            .py(1.)
                            .radius(1.)
                            .fill(c(0x10181f)),
                    )
                    .child(el().h(3.));
            }
            lane = lane.child(scrub(block, len, begin, end - begin, Some(id.into())));
        }
        lane = lane.child(el().size(1., 40.).absolute(pointer, 0.).fill(c(HEAD)));
        lanes = lanes.child(row().child(key).child(lane));
    }
    root.child(lanes)
}
pub(super) fn view(s: &Editor, cx: &mut Cx<Editor>) -> El {
    let (width, _) = cx.window_size();
    if s.full {
        return col()
            .w_full()
            .h_full()
            .fill(c(BASE))
            .child(monitor(s, width));
    }
    let mut body = row().grow(1.).fill(c(BASE));
    let mut available = width;
    if !s.library_hidden {
        body = body.child(library(s));
        available -= 240.;
    }
    if s.desk {
        available -= 280.;
    }
    body = body.child(if s.workspace == Workspace::Edit {
        monitor(s, available)
    } else {
        studio(s)
    });
    if s.desk {
        body = body.child(desk(s));
    }
    col()
        .w_full()
        .h_full()
        .fill(c(BASE))
        .child(topbar(s, width))
        .child(nav(s))
        .child(body)
        .child(timeline(s, width))
        .on_drop_files(|s: &mut Editor, files, _| {
            if s.project.is_null() {
                if let Some(path) = files.first() {
                    s.send(json!({"action":"open","path":path}));
                }
            } else {
                s.send(json!({"action":"import","paths":files}));
            }
        })
}

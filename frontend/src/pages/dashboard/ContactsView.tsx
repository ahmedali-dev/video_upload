import { useState } from "react";
import type { Contact } from "../../api/client";
import { useI18n } from "../../i18n/I18nContext";
import { useDashboard } from "./context";
import { Dropdown } from "../../components/Dropdown";
import { CC_FLAGS, normNum } from "./helpers";
import {
  CheckDashIcon,
  CloseDashIcon,
  IconBtn,
  PencilIcon,
  PlusDashIcon,
  SearchIcon,
  TrashFillIcon,
} from "./icons";
import { Skel } from "./Stat";

// Contacts view, ported from the legacy ContactsView.jsx.
export const CC_OPTIONS = [
  { value: "+966", label: "Saudi Arabia (+966)" },
  { value: "+971", label: "United Arab Emirates (+971)" },
  { value: "+965", label: "Kuwait (+965)" },
  { value: "+974", label: "Qatar (+974)" },
  { value: "+973", label: "Bahrain (+973)" },
  { value: "+968", label: "Oman (+968)" },
  { value: "+20", label: "Egypt (+20)" },
  { value: "+962", label: "Jordan (+962)" },
  { value: "+1", label: "United States (+1)" },
  { value: "+44", label: "United Kingdom (+44)" },
];

function ContactRow({ c }: { c: Contact }) {
  const { t } = useI18n();
  const dash = useDashboard();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(c.name || "");
  const [phone, setPhone] = useState("+" + c.phone);
  if (!editing) {
    return (
      <div className="crow" data-phone={c.phone}>
        <span className="cav">{(c.name || "?").trim().charAt(0).toUpperCase() || "?"}</span>
        <div className="cmeta">
          <b>{c.name || t("cNoName")}</b>
          <span>{"+" + c.phone}</span>
        </div>
        <div className="cactions">
          <button
            type="button"
            className="cbtn"
            onClick={() => {
              setName(c.name || "");
              setPhone("+" + c.phone);
              setEditing(true);
            }}
          >
            <PencilIcon />
            {" " + t("cEdit")}
          </button>
          <button type="button" className="cbtn danger" onClick={() => dash.removeContact(c)}>
            <TrashFillIcon />
            {" " + t("cDel")}
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className="crow editing" data-phone={c.phone}>
      <input
        className="field"
        type="text"
        maxLength={100}
        value={name}
        onChange={(e) => setName(e.target.value)}
        aria-label={t("cNameL")}
        autoFocus
      />
      <input
        className="field"
        type="tel"
        dir="ltr"
        value={phone}
        onChange={(e) => setPhone(e.target.value)}
        aria-label={t("cPhoneL")}
      />
      <IconBtn
        icon={<CheckDashIcon />}
        label={t("save")}
        className="btn primary sm"
        onClick={() => {
          void dash
            .saveContactEdit(c.phone, normNum(phone), name.trim() || null)
            .then((err) => {
              if (!err) setEditing(false);
            });
        }}
      />
      <IconBtn
        icon={<CloseDashIcon />}
        label={t("cancelOne")}
        className="btn sm"
        onClick={() => setEditing(false)}
      />
    </div>
  );
}

export function ContactsView() {
  const { t } = useI18n();
  const dash = useDashboard();
  const contacts = dash.contacts ?? [];
  const loaded = dash.contacts !== null;
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [err, setErr] = useState("");
  const [adding, setAdding] = useState(false);
  const [q, setQ] = useState("");

  const digits = q.trim().toLowerCase().replace(/\D/g, "");
  const ql = q.trim().toLowerCase();
  const list = contacts.filter(
    (c) => !ql || (c.name || "").toLowerCase().includes(ql) || (digits && c.phone.includes(digits)),
  );

  const add = async (): Promise<void> => {
    if (!phone.trim()) {
      setErr(t("cNoPhone"));
      return;
    }
    setAdding(true);
    setErr("");
    const res = await dash.addContact(normNum(phone, dash.cc), name.trim() || null);
    if (res === null) {
      setName("");
      setPhone("");
    } else {
      setErr(res);
    }
    setAdding(false);
  };

  return (
    <section className="view-anim">
      <div className="panel panel-mb">
        <div className="panel-head">
          <div>
            <h2>{t("cAddT")}</h2>
            <p>{t("cAddSub")}</p>
          </div>
        </div>
        <div className="cform">
          <div className="cfield">
            <label htmlFor="cName">{t("cNameL")}</label>
            <input
              id="cName"
              type="text"
              maxLength={100}
              className="field"
              autoComplete="off"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("waNameHint")}
            />
          </div>
          <div className="cfield">
            <label htmlFor="cPhone">{t("cPhoneL")}</label>
            <div className="wa-cc-row">
              <div className="wa-cc">
                <span aria-hidden="true">{CC_FLAGS[dash.cc] || ""}</span>
                <Dropdown
                  value={dash.cc}
                  onChange={dash.setCc}
                  ariaLabel="Country code"
                  options={CC_OPTIONS}
                />
              </div>
              <input
                id="cPhone"
                type="tel"
                className="field field-flex"
                dir="ltr"
                autoComplete="off"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                placeholder={t("cPhoneHint")}
              />
            </div>
          </div>
          <IconBtn
            icon={<PlusDashIcon />}
            label={t("cAdd")}
            className="btn primary"
            disabled={adding}
            onClick={() => void add()}
          />
        </div>
        <p className="derr" role="alert" hidden={!err}>
          {err}
        </p>
      </div>
      <div className="bar">
        <div className="search">
          <SearchIcon />
          <input
            type="search"
            autoComplete="off"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={t("cSearch")}
            aria-label={t("cSearch")}
          />
          <button
            className="clear"
            type="button"
            hidden={!q}
            aria-label={t("clearSearch")}
            onClick={() => setQ("")}
          >
            <CloseDashIcon />
          </button>
        </div>
        <span className="spacer" />
        <span className="sub2">
          {contacts.length === 1 ? t("cTotal1") : t("cTotal", { n: String(contacts.length) })}
        </span>
      </div>
      <div className="clist">
        {!loaded
          ? Array.from({ length: 3 }, (_, i) => (
              <div className="skel-crow" key={i} aria-hidden="true">
                <span className="skel skel-av" />
                <div className="cmeta">
                  <Skel w="42%" h={13} />
                  <Skel w="60%" h={11} />
                </div>
                <div className="cactions">
                  <Skel w="64px" h={30} />
                  <Skel w="64px" h={30} />
                </div>
              </div>
            ))
          : list.map((c) => <ContactRow key={c.phone} c={c} />)}
      </div>
      <p className="empty" hidden={list.length > 0}>
        {contacts.length ? t("cNone") : t("cEmpty")}
      </p>
    </section>
  );
}

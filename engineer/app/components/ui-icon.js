const paths = {
  clip: "M8 13l6-6a3 3 0 014 4l-8 8a4.3 4.3 0 01-6-6l8-8m-3 9 6-6",
  file: "M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6m-6 4h6",
  drawing: "M5 4h14v16H5z M8 16l3-7 5 7z",
  eye: "M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
  task: "M8 5H5v16h14V5h-3 M9 3h6v4H9z M8 14l2 2 5-5",
  sliders: "M4 7h5m4 0h7M4 17h11m4 0h1 M9 4v6m6 4v6",
  circle: "M19 12a7 7 0 1 1-14 0 7 7 0 0 1 14 0z",
  line: "M5 19 19 5",
  polyline: "M4 18l5-10 5 5 6-7",
  block: "M5 5h14v14H5z M5 12h14m-7-7v14",
  entity: "M12 3l9 9-9 9-9-9z",
  web: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M3 12h18M12 3c4 5 4 13 0 18-4-5-4-13 0-18z",
  chevron: "m9 5 7 7-7 7",
  close: "m6 6 12 12M18 6 6 18",
  plus: "M12 5v14M5 12h14",
  refresh: "M20 10a8 8 0 1 0 0 5m0-10v5h-5",
  folder: "M3 7V5h7l2 2h9v13H3z",
  more: "M5 12h.1m6.9 0h.1m6.9 0h.1",
  chat: "M4 4h16v12H9l-5 4z",
  books: "M4 4h5v16H4zm5 0h5v16H9zm5 1 4-1 4 15-4 1z",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5M6.5 17.5 5 19",
  moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z",
  panel: "M4 4h16v16H4z M10 4v16",
  expand: "M9 4H4v5M15 4h5v5M15 20h5v-5M9 20H4v-5",
  ruler: "M3 16 16 3l5 5L8 21H3z M12 7l2 2m-5 1 2 2m-5 1 2 2",
  layout: "M4 5h16v14H4z M4 11h16 M10 11v8",
  note: "M5 4h14v16H5z M8 9h8m-8 4h8m-8 4h5",
};

export default function Icon({ name }) {
  return <svg className="ui-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}

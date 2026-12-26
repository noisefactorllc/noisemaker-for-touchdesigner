search synth, filter
seed 7
part base { noise() }
part tone {
  let m = 1
  .invert(mode: m, _id: "fx")
}
part soft {
  let m = 0
  .invert(mode: m, _id: "soft")
}
part pair {
  .use(pick(tone, soft), m: 1, _id: "chosen")
  maybe(1) { .use(tone, _seed: 42, _id: "again") }
}
use(base).use(pair, _id: "first").use(pair, _id: "second").write(o0)
render(o0)

search synth, points, render
migration 9

perlin(scale: 35, colorMode: rgb)
  .write(o1)

perlin(scale: 22, octaves: 4, colorMode: mono)
  .write(o2)

solid()
  .pointsEmit(stateSize: x256)
  .heightGrid(heightTex: read(o2), diffuseTex: read(o1), heightScale: 25)
  .pointsBillboardRender(viewMode: perspective, rotation: vec3(31.512679, 0, 0), translation: vec3(0, -0.3, 3.55), zoom: 0.8, focalDistance: 1.625, sizeDistance: 3.75, brightnessDistance: 4.5, pointSize: 2, density: 100, intensity: 0, inputIntensity: 0, depositOpacity: 65, aperture: 1.5)
  .write(o0)

render(o0)
